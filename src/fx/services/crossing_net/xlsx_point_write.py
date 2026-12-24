"""点位表已齐时，只改目标坐标格。

真实 ``date.xlsx`` 往往有几十张计算表，点位表 XML 本身也可能上千万字符。
openpyxl 整本打开再保存要几十秒。档号行和坐标列都已经在时，只替换这两格数字，
其它 zip 成员原样拷贝，公式缓存也不会被清掉。

缺表、缺列、缺档号行，或目标格还不是普通数字格时，返回 ``None``，
由调用方退回 openpyxl 补表。
"""

from __future__ import annotations

import re
import zipfile
from io import BytesIO

from openpyxl.utils.cell import get_column_letter

from fx.domain.crossing_net import CrossingNetPrefs, CrossingPointField, XY, normalize_prefs
from fx.services.crossing_net.xlsx_cells import CrossingSheetView, CrossingWorkbookView
from fx.services.excel.ooxml import resolve_worksheet_zip_member

_CELL_RE_TEMPLATE = r'<c r="{ref}"([^>/]*)(?:/>|>.*?</c>)'


def try_write_existing_point_cells(
    data: bytes,
    span_name: str,
    field_def: CrossingPointField,
    point: XY,
    prefs: CrossingNetPrefs,
) -> bytes | None:
    """
    在已有档号行上写入一组坐标。

    成功时返回新的工作簿字节；当前结构不够快写时返回 ``None``。
    """
    prefs = normalize_prefs(prefs)
    view = CrossingWorkbookView(data).open_sheet(prefs.workbook_sheet_name)
    if view is None:
        return None
    target = _existing_point_target(view, span_name, field_def, prefs)
    if target is None:
        return None
    row, x_col, y_col = target
    x_ref = f"{get_column_letter(x_col)}{row}"
    y_ref = f"{get_column_letter(y_col)}{row}"
    try:
        with zipfile.ZipFile(BytesIO(data), "r") as zin:
            member = resolve_worksheet_zip_member(zin, view.sheet_name)
            if member is None:
                return None
            sheet_xml = zin.read(member).decode("utf-8")
            updated = _write_numeric_cell(sheet_xml, row, x_col, point.x)
            if updated is None:
                return None
            updated = _write_numeric_cell(updated, row, y_col, point.y)
            if updated is None:
                return None
            return _replace_zip_member(zin, member, updated.encode("utf-8"))
    except (zipfile.BadZipFile, KeyError, OSError, UnicodeDecodeError):
        return None


def _existing_point_target(
    view: CrossingSheetView,
    span_name: str,
    field_def: CrossingPointField,
    prefs: CrossingNetPrefs,
) -> tuple[int, int, int] | None:
    """已有档号行和坐标列时，返回 ``(行, X列, Y列)``。"""
    layout = view.layout(prefs)
    span_col = layout.column(prefs.span_column_header)
    x_col = layout.column(field_def.header_x)
    y_col = layout.column(field_def.header_y)
    if span_col is None or x_col is None or y_col is None:
        return None
    rows = view.find_span_rows(layout, span_col, span_name)
    if not rows:
        return None
    row = rows[0]
    if not _is_plain_number_or_empty(view.value(row, x_col)):
        return None
    if not _is_plain_number_or_empty(view.value(row, y_col)):
        return None
    return row, x_col, y_col


def _is_plain_number_or_empty(value: object) -> bool:
    """快写只覆盖空格或数字。公式格留给 openpyxl，避免拆掉计算链。"""
    if value is None or value == "":
        return True
    if isinstance(value, bool):
        return False
    if isinstance(value, (int, float)):
        return True
    if isinstance(value, str) and value.startswith("="):
        return False
    try:
        float(value)
    except (TypeError, ValueError):
        return False
    return True


def _write_numeric_cell(sheet_xml: str, row: int, col: int, value: float) -> str | None:
    """已有格子就改数字；格子不在时插进对应行。行也不在时返回 ``None``。"""
    ref = f"{get_column_letter(col)}{row}"
    replaced = _replace_numeric_cell(sheet_xml, ref, value)
    if replaced is not None:
        return replaced
    return _insert_numeric_cell(sheet_xml, row, col, value)


def _replace_numeric_cell(sheet_xml: str, ref: str, value: float) -> str | None:
    """把已有格子改成数字。格子还不存在时返回 ``None``。"""
    pattern = re.compile(_CELL_RE_TEMPLATE.format(ref=re.escape(ref)), re.DOTALL)
    match = pattern.search(sheet_xml)
    if match is None:
        return None
    attrs = re.sub(r'\s+t="[^"]*"', "", match.group(1))
    replacement = f'<c r="{ref}"{attrs} t="n"><v>{_format_number(value)}</v></c>'
    return sheet_xml[: match.start()] + replacement + sheet_xml[match.end() :]


def _insert_numeric_cell(sheet_xml: str, row: int, col: int, value: float) -> str | None:
    """在已有行里按列序插入一个数字格。"""
    row_pattern = re.compile(rf'<row r="{row}"([^>]*)(?:/>|>(.*?)</row>)', re.DOTALL)
    match = row_pattern.search(sheet_xml)
    if match is None:
        return None
    ref = f"{get_column_letter(col)}{row}"
    cell = f'<c r="{ref}" t="n"><v>{_format_number(value)}</v></c>'
    attrs = match.group(1)
    inner = match.group(2)
    if inner is None:
        new_row = f'<row r="{row}"{attrs}>{cell}</row>'
    else:
        new_row = f'<row r="{row}"{attrs}>{_insert_cell_in_order(inner, col, cell)}</row>'
    return sheet_xml[: match.start()] + new_row + sheet_xml[match.end() :]


def _insert_cell_in_order(inner: str, col: int, cell: str) -> str:
    """把新格子插到同一行里第一个更大列号之前。"""
    for match in re.finditer(r'<c r="([A-Z]+)(\d+)"', inner):
        existing_col = _column_index(match.group(1))
        if existing_col > col:
            return inner[: match.start()] + cell + inner[match.start() :]
    return inner + cell


def _column_index(letters: str) -> int:
    """Excel 列字母转成 1-based 列号。"""
    value = 0
    for char in letters:
        value = value * 26 + (ord(char) - 64)
    return value


def _format_number(value: float) -> str:
    """坐标按普通小数写出，避免科学计数法。"""
    text = f"{float(value):.12f}".rstrip("0").rstrip(".")
    return text if text else "0"


def _replace_zip_member(zin: zipfile.ZipFile, member: str, payload: bytes) -> bytes:
    """只替换一张表的 XML，其余成员按原压缩方式拷贝。"""
    out = BytesIO()
    with zipfile.ZipFile(out, "w") as zout:
        for info in zin.infolist():
            data = payload if info.filename == member else zin.read(info.filename)
            zout.writestr(info, data)
    return out.getvalue()


__all__ = ["try_write_existing_point_cells"]
