"""读点位表只解析 zip 里的表 XML。

读取不需要改文件，扫一张表的 XML 比整本打开工作簿快得多。
同一份字节会反复回读，解析结果按内容摘要缓存，避免 date.xlsx 这种宽表每次重扫。
"""

from __future__ import annotations

import hashlib
import re
import zipfile
from collections import OrderedDict
from dataclasses import dataclass
from io import BytesIO
from xml.etree import ElementTree as ET

from openpyxl.utils.cell import column_index_from_string

from fx.features.crossing_net.domain.crossing_net import CrossingNetPrefs
from fx.features.crossing_net.infrastructure.sheet_layout import (
    HEADER_SCAN_ROWS,
    CrossingSheetLayout,
    find_sheet_name,
    normalize_header_text,
    normalize_span_name,
)
from fx.core.document.excel.ooxml import resolve_worksheet_zip_member

_CELL_REF_RE = re.compile(r"^\$?([A-Za-z]+)\$?(\d+)$")
_EMPTY_SPAN_STOP = 40
_SHEET_CACHE: OrderedDict[tuple[str, str], CrossingSheetView] = OrderedDict()
_SHEET_CACHE_LIMIT = 6


@dataclass(frozen=True, slots=True)
class CrossingSheetView:
    """一张点位表的稀疏格子。行列都从 1 起算。"""

    sheet_name: str
    cells: dict[tuple[int, int], object]
    max_row: int
    formula_cells: frozenset[tuple[int, int]] = frozenset()
    """仍带公式的格子。缓存值只是上次计算结果，不能当成采集坐标。"""

    def value(self, row: int, col: int) -> object:
        """读取显示值；空格返回 ``None``。"""
        return self.cells.get((row, col))

    def is_formula(self, row: int, col: int) -> bool:
        """这一格是不是公式。公式格留给写入覆盖，读取时不当成已采集点。"""
        return (row, col) in self.formula_cells

    def layout(self, prefs: CrossingNetPrefs) -> CrossingSheetLayout:
        """按「档号」表头定位列。"""
        span_header = normalize_header_text(prefs.span_column_header)
        header_row = 1
        scan_limit = max(HEADER_SCAN_ROWS, 1)
        for row in range(1, min(scan_limit, max(self.max_row, 1)) + 1):
            if span_header in self.header_map(row):
                header_row = row
                break
        return CrossingSheetLayout(
            header_row=header_row,
            first_data_row=header_row + 1,
            headers=self.header_map(header_row),
        )

    def header_map(self, row: int) -> dict[str, int]:
        """指定行的规范化表头 → 1-based 列号。"""
        mapping: dict[str, int] = {}
        columns = [col for (cell_row, col) in self.cells if cell_row == row]
        for col in columns:
            text = normalize_header_text(self.value(row, col))
            if text:
                mapping[text] = col
        return mapping

    def find_span_row(self, layout: CrossingSheetLayout, span_col: int, span_name: str) -> int | None:
        """查找档号所在行（第一个匹配行）。"""
        rows = self.find_span_rows(layout, span_col, span_name)
        return rows[0] if rows else None

    def find_span_rows(self, layout: CrossingSheetLayout, span_col: int, span_name: str) -> list[int]:
        """
        查找档号所在的所有行。

        工作簿里偶尔会出现同名档号占两行：一行有坐标、另一行空着。
        上层据此挑真正有数据的那一行，而不是死认第一个匹配行。
        """
        target = normalize_span_name(span_name)
        if not target:
            return []
        found: list[int] = []
        empty_streak = 0
        row = layout.first_data_row
        hard_limit = max(self.max_row, layout.first_data_row) + _EMPTY_SPAN_STOP
        while row <= hard_limit:
            name = normalize_span_name(self.value(row, span_col))
            if name:
                if name == target:
                    found.append(row)
                empty_streak = 0
            else:
                empty_streak += 1
                if empty_streak >= _EMPTY_SPAN_STOP and row >= max(self.max_row, layout.first_data_row):
                    break
            row += 1
        return found


class CrossingWorkbookView:
    """只解析点位读写需要的工作表名、共享字符串和目标表。"""

    def __init__(self, workbook_bytes: bytes) -> None:
        self._bytes = workbook_bytes

    def sheet_names(self) -> list[str]:
        """按工作簿顺序返回表名。解析失败时返回空列表。"""
        try:
            with zipfile.ZipFile(BytesIO(self._bytes), "r") as zin:
                return _workbook_sheet_names(zin)
        except (zipfile.BadZipFile, ET.ParseError, KeyError, OSError):
            return []

    def open_sheet(self, expected_name: str) -> CrossingSheetView | None:
        """打开指定表。表不存在或 XML 读不出来时返回 ``None``。"""
        digest = hashlib.sha256(self._bytes).hexdigest()
        cached = _SHEET_CACHE.get((digest, expected_name))
        if cached is not None:
            _SHEET_CACHE.move_to_end((digest, expected_name))
            return cached
        try:
            with zipfile.ZipFile(BytesIO(self._bytes), "r") as zin:
                names = _workbook_sheet_names(zin)
                sheet_name = find_sheet_name(names, expected_name)
                if sheet_name is None:
                    return None
                member = resolve_worksheet_zip_member(zin, sheet_name)
                if member is None:
                    return None
                shared = _load_shared_strings(zin)
                cells, max_row, formula_cells = _parse_sheet_cells(zin.read(member), shared)
                view = CrossingSheetView(
                    sheet_name=sheet_name,
                    cells=cells,
                    max_row=max_row,
                    formula_cells=formula_cells,
                )
                _remember_sheet_view(digest, expected_name, view)
                if sheet_name != expected_name:
                    _remember_sheet_view(digest, sheet_name, view)
                return view
        except (zipfile.BadZipFile, ET.ParseError, KeyError, ValueError, OSError):
            return None


def _workbook_sheet_names(zin: zipfile.ZipFile) -> list[str]:
    root = ET.fromstring(zin.read("xl/workbook.xml"))
    names: list[str] = []
    for element in root.iter():
        if _local(element.tag) == "sheet" and element.get("name"):
            names.append(str(element.get("name")))
    return names


def _load_shared_strings(zin: zipfile.ZipFile) -> list[str]:
    try:
        raw = zin.read("xl/sharedStrings.xml")
    except KeyError:
        return []
    root = ET.fromstring(raw)
    values: list[str] = []
    for item in root:
        if _local(item.tag) != "si":
            continue
        values.append(_rich_text(item))
    return values


def _parse_sheet_cells(
    sheet_xml: bytes,
    shared: list[str],
) -> tuple[dict[tuple[int, int], object], int, frozenset[tuple[int, int]]]:
    root = ET.fromstring(sheet_xml)
    cells: dict[tuple[int, int], object] = {}
    formula_cells: set[tuple[int, int]] = set()
    max_row = 0
    merges = _merge_origins(root)
    for cell in root.iter():
        if _local(cell.tag) != "c":
            continue
        ref = cell.get("r") or ""
        parsed = _split_ref(ref)
        if parsed is None:
            continue
        row, col = parsed
        cells[(row, col)] = _cell_display(cell, shared)
        if _child(cell, "f") is not None:
            formula_cells.add((row, col))
        if row > max_row:
            max_row = row
    for (row, col), origin in merges.items():
        if (row, col) not in cells and origin in cells:
            cells[(row, col)] = cells[origin]
        if origin in formula_cells:
            formula_cells.add((row, col))
    return cells, max_row, frozenset(formula_cells)


def _merge_origins(root: ET.Element) -> dict[tuple[int, int], tuple[int, int]]:
    origins: dict[tuple[int, int], tuple[int, int]] = {}
    for element in root.iter():
        if _local(element.tag) != "mergeCell":
            continue
        ref = element.get("ref") or ""
        if ":" not in ref:
            continue
        start, end = ref.split(":", 1)
        first = _split_ref(start)
        last = _split_ref(end)
        if first is None or last is None:
            continue
        for row in range(first[0], last[0] + 1):
            for col in range(first[1], last[1] + 1):
                origins[(row, col)] = first
    return origins


def _cell_display(cell: ET.Element, shared: list[str]) -> object:
    """公式格优先用缓存结果，其余按共享字符串、内联文本或数字读取。"""
    cell_type = cell.get("t")
    formula = _child(cell, "f")
    cached = _child(cell, "v")
    if formula is not None:
        if cached is None or cached.text is None:
            text = "".join(formula.itertext()).strip()
            return f"={text}" if text and not text.startswith("=") else text
        return _typed_value(cell_type, cached.text, shared)
    if cell_type == "inlineStr":
        inline = _child(cell, "is")
        return _rich_text(inline) if inline is not None else ""
    if cached is None or cached.text is None:
        return None
    return _typed_value(cell_type, cached.text, shared)


def _typed_value(cell_type: str | None, text: str, shared: list[str]) -> object:
    if cell_type == "s":
        index = int(text)
        if 0 <= index < len(shared):
            return shared[index]
        return ""
    if cell_type in {"str", "inlineStr"}:
        return text
    if cell_type == "b":
        return text == "1"
    if cell_type == "e":
        return text
    try:
        if "." in text or "e" in text.lower():
            return float(text)
        return int(text)
    except ValueError:
        return text


def _rich_text(element: ET.Element) -> str:
    parts: list[str] = []
    for node in element.iter():
        if _local(node.tag) == "t" and node.text:
            parts.append(node.text)
    return "".join(parts)


def _split_ref(ref: str) -> tuple[int, int] | None:
    matched = _CELL_REF_RE.match(ref.strip())
    if matched is None:
        return None
    return int(matched.group(2)), int(column_index_from_string(matched.group(1)))


def _remember_sheet_view(digest: str, sheet_name: str, view: CrossingSheetView) -> None:
    """记下刚解析完的点位表。只留最近几张。"""
    key = (digest, sheet_name)
    _SHEET_CACHE[key] = view
    _SHEET_CACHE.move_to_end(key)
    while len(_SHEET_CACHE) > _SHEET_CACHE_LIMIT:
        _SHEET_CACHE.popitem(last=False)


def clear_sheet_view_cache() -> None:
    """测试或工作区切换时清空点位表缓存。"""
    _SHEET_CACHE.clear()


def remember_updated_sheet_view(
    old_bytes: bytes,
    new_bytes: bytes,
    sheet_name: str,
    updates: dict[tuple[int, int], object],
) -> None:
    """坐标格改完后，把新字节对应的点位表直接记下来，回读不必再扫一遍 XML。"""
    old = CrossingWorkbookView(old_bytes).open_sheet(sheet_name)
    if old is None:
        return
    cells = dict(old.cells)
    formulas = set(old.formula_cells)
    for key, value in updates.items():
        cells[key] = value
        formulas.discard(key)
    view = CrossingSheetView(
        sheet_name=old.sheet_name,
        cells=cells,
        max_row=old.max_row,
        formula_cells=frozenset(formulas),
    )
    digest = hashlib.sha256(new_bytes).hexdigest()
    _remember_sheet_view(digest, sheet_name, view)
    if old.sheet_name != sheet_name:
        _remember_sheet_view(digest, old.sheet_name, view)


def _local(tag: str) -> str:
    return tag.rpartition("}")[2] if "}" in tag else tag


def _child(parent: ET.Element, local: str) -> ET.Element | None:
    for child in parent:
        if _local(child.tag) == local:
            return child
    return None


__all__ = [
    "CrossingSheetView",
    "CrossingWorkbookView",
    "clear_sheet_view_cache",
    "remember_updated_sheet_view",
]
