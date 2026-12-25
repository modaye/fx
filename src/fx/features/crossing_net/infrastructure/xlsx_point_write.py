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

from fx.features.crossing_net.domain.crossing_net import CrossingNetPrefs, CrossingPointField, XY, normalize_prefs
from fx.features.crossing_net.infrastructure.xlsx_cells import (
    CrossingSheetView,
    CrossingWorkbookView,
    remember_updated_sheet_view,
)
from fx.core.document.excel.ooxml import resolve_worksheet_zip_member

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
            saved = _replace_zip_member(zin, member, updated.encode("utf-8"))
            remember_updated_sheet_view(
                data,
                saved,
                view.sheet_name,
                {(row, x_col): point.x, (row, y_col): point.y},
            )
            return saved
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
    row = _write_span_row(view, rows, layout, prefs)
    if not _is_plain_number_or_empty(view.value(row, x_col)):
        return None
    if not _is_plain_number_or_empty(view.value(row, y_col)):
        return None
    return row, x_col, y_col


def _write_span_row(
    view: CrossingSheetView,
    rows: list[int],
    layout,
    prefs: CrossingNetPrefs,
) -> int:
    """
    写入时落到回读会用的那一行。

    同名档号占两行时，空着的首行不能接新坐标，否则表上仍显示另一行的旧值。
    """
    from fx.features.crossing_net.domain.crossing_net import ROPE_TENSION_FIELDS, visible_point_fields

    def _as_float(value: object) -> float | None:
        if value is None or value == "":
            return None
        try:
            return float(value)
        except (TypeError, ValueError):
            return None

    def _has_data(row: int) -> bool:
        for field_def in visible_point_fields(prefs):
            x_col = layout.column(field_def.header_x)
            y_col = layout.column(field_def.header_y)
            if x_col is None or y_col is None:
                continue
            if view.is_formula(row, x_col) or view.is_formula(row, y_col):
                continue
            if _as_float(view.value(row, x_col)) is not None and _as_float(view.value(row, y_col)) is not None:
                return True
        for field_def in ROPE_TENSION_FIELDS:
            col = layout.column(field_def.header)
            if col is not None and _as_float(view.value(row, col)) is not None:
                return True
        for header in (prefs.scale_x_header, prefs.scale_y_header, "弧垂"):
            col = layout.column(header)
            if col is not None and _as_float(view.value(row, col)) is not None:
                return True
        return False

    for row in rows:
        if _has_data(row):
            return row
    return rows[0]


def _is_plain_number_or_empty(value: object) -> bool:
    """快写覆盖空格、数字和公式残留。锚点列本来就是采集值，公式缓存不能挡住写入。"""
    if value is None or value == "":
        return True
    if isinstance(value, bool):
        return False
    if isinstance(value, (int, float)):
        return True
    if isinstance(value, str) and value.startswith("="):
        return True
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
    span = _cell_span(sheet_xml, ref)
    if span is None:
        return None
    start, end, attrs = span
    attrs = re.sub(r'\s+t="[^"]*"', "", attrs)
    replacement = f'<c r="{ref}"{attrs} t="n"><v>{_format_number(value)}</v></c>'
    return sheet_xml[:start] + replacement + sheet_xml[end:]


def _cell_span(sheet_xml: str, ref: str) -> tuple[int, int, str] | None:
    """定位一个格子的起止位置和属性。大表不用正则扫整页。"""
    token = f'<c r="{ref}"'
    start = 0
    while True:
        found = sheet_xml.find(token, start)
        if found < 0:
            return None
        after = found + len(token)
        if after < len(sheet_xml) and sheet_xml[after] not in {'"', " ", "/", ">"}:
            start = after
            continue
        tag_end = sheet_xml.find(">", after)
        if tag_end < 0:
            return None
        attrs = sheet_xml[after:tag_end]
        if attrs.endswith("/"):
            return found, tag_end + 1, attrs[:-1]
        close = sheet_xml.find("</c>", tag_end)
        if close < 0:
            return None
        return found, close + 4, attrs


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
    """只替换一张表的 XML，其余成员按原压缩字节拷贝。"""
    out = BytesIO()
    with zipfile.ZipFile(out, "w") as zout:
        for info in zin.infolist():
            if info.filename == member:
                zout.writestr(info.filename, payload, compress_type=info.compress_type)
                continue
            if not _copy_zip_member_raw(zin, zout, info):
                zout.writestr(info, zin.read(info.filename))
    return out.getvalue()


def _copy_zip_member_raw(zin: zipfile.ZipFile, zout: zipfile.ZipFile, info: zipfile.ZipInfo) -> bool:
    """
    把未改动的 zip 成员按原压缩字节拷过去。

    重新压缩会改掉计算表的压缩大小。带数据描述符或 zip64 的成员交回普通拷贝。
    """
    if info.flag_bits & 0x08:
        return False
    source = zin.fp
    target = zout.fp
    if source is None or target is None:
        return False
    source.seek(info.header_offset)
    local = source.read(30)
    if len(local) != 30 or local[:4] != b"PK\x03\x04":
        return False
    name_len = int.from_bytes(local[26:28], "little")
    extra_len = int.from_bytes(local[28:30], "little")
    header = local + source.read(name_len + extra_len)
    compressed = source.read(info.compress_size)
    if len(compressed) != info.compress_size:
        return False
    offset = target.tell()
    target.write(header)
    target.write(compressed)
    copied = zipfile.ZipInfo(filename=info.filename, date_time=info.date_time)
    copied.compress_type = info.compress_type
    copied.comment = info.comment
    copied.extra = info.extra
    copied.create_system = info.create_system
    copied.create_version = info.create_version
    copied.extract_version = info.extract_version
    copied.flag_bits = info.flag_bits
    copied.volume = info.volume
    copied.internal_attr = info.internal_attr
    copied.external_attr = info.external_attr
    copied.CRC = info.CRC
    copied.compress_size = info.compress_size
    copied.file_size = info.file_size
    copied.header_offset = offset
    zout.filelist.append(copied)
    zout.NameToInfo[copied.filename] = copied
    zout.start_dir = target.tell()
    zout._didModify = True
    return True


__all__ = ["try_write_existing_point_cells"]
