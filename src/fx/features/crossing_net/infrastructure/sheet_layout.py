"""跨越封网点位表的表头定位、档号匹配与单元格取值。

表格预览走 calamine，能直接看到缓存后的显示值；点位读写走 openpyxl。
两边若各自假定「第 1 行就是表头、格子里一定是数字」，就会出现预览有坐标、
面板却读不到，或按表建档得到空档号列表。这里把定位规则收成一处，读写共用。
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Any

from openpyxl.cell.cell import MergedCell
from openpyxl.worksheet.worksheet import Worksheet

from fx.features.crossing_net.domain.crossing_net import CrossingNetPrefs
from fx.core.document.excel.text import excel_cell_text

#: 表头向下扫描的最大行数，覆盖标题行 + 多行合并表头。
HEADER_SCAN_ROWS = 15
#: 连续空档号达到该行数后停止向下扫描，避免被远处格式化空行拖住。
_EMPTY_SPAN_STOP = 40
_ZERO_WIDTH = dict.fromkeys(map(ord, "\u200b\u200c\u200d\ufeff"), None)
_DASHES = str.maketrans({
    "－": "-",
    "—": "-",
    "–": "-",
    "−": "-",
    "﹣": "-",
})


@dataclass(frozen=True, slots=True)
class CrossingSheetLayout:
    """一张「跨越封网」表的表头行、数据起始行与列映射。"""

    header_row: int
    first_data_row: int
    headers: dict[str, int]

    def column(self, header: str) -> int | None:
        """按规范化表头取 1-based 列号。"""
        return self.headers.get(normalize_header_text(header))


def normalize_header_text(value: Any) -> str:
    """表头比对用文本：去空白、零宽字符，并去掉内部空格。"""
    text = excel_cell_text(value).translate(_ZERO_WIDTH).replace("\u3000", " ")
    return re.sub(r"\s+", "", text)


def normalize_span_name(value: Any) -> str:
    """档号比对用文本：统一连字符并去掉空白。"""
    text = excel_cell_text(value).translate(_ZERO_WIDTH).translate(_DASHES)
    return re.sub(r"\s+", "", text)


def find_sheet_name(sheetnames: list[str], expected: str) -> str | None:
    """按去空白后的名字查找工作表，找不到返回 ``None``。"""
    target = expected.strip()
    for name in sheetnames:
        if name.strip() == target:
            return name
    return None


def resolve_sheet_layout(ws: Worksheet, prefs: CrossingNetPrefs) -> CrossingSheetLayout:
    """定位档号表头所在行，并生成规范化表头到列号的映射。

    优先找含「档号」列名的那一行；找不到时回退到第 1 行，保持旧表可写。
    """
    span_header = normalize_header_text(prefs.span_column_header)
    header_row = 1
    scan_limit = max(HEADER_SCAN_ROWS, 1)
    max_row = ws.max_row or scan_limit
    for row in range(1, min(scan_limit, max(max_row, 1)) + 1):
        headers = header_map_on_row(ws, row)
        if span_header in headers:
            header_row = row
            break
    headers = header_map_on_row(ws, header_row)
    return CrossingSheetLayout(
        header_row=header_row,
        first_data_row=header_row + 1,
        headers=headers,
    )


def header_map_on_row(ws: Worksheet, row: int) -> dict[str, int]:
    """指定行的规范化表头 → 1-based 列号；重名时保留最右侧一列。"""
    mapping: dict[str, int] = {}
    max_col = _used_column_count(ws, row)
    for col in range(1, max_col + 1):
        text = normalize_header_text(cell_raw_value(ws, row, col))
        if text:
            mapping[text] = col
    return mapping


def cell_raw_value(ws: Worksheet, row: int, col: int) -> Any:
    """读取单元格；合并格取左上角的值。"""
    cell = ws.cell(row=row, column=col)
    if isinstance(cell, MergedCell):
        origin = _merge_origin(ws, row, col)
        if origin is not None:
            return ws.cell(row=origin[0], column=origin[1]).value
        return None
    return cell.value


def cell_display_value(
    ws: Worksheet,
    row: int,
    col: int,
    cached_ws: Worksheet | None = None,
) -> Any:
    """读取显示值：公式优先用缓存结果，没有缓存时退回原文。"""
    raw = cell_raw_value(ws, row, col)
    if cached_ws is None or not _is_formula(raw):
        return raw
    cached = cell_raw_value(cached_ws, row, col)
    return raw if cached is None else cached


def iter_span_rows(
    ws: Worksheet,
    layout: CrossingSheetLayout,
    span_col: int,
    cached_ws: Worksheet | None = None,
) -> list[tuple[int, str]]:
    """列出数据区非空档号 ``(行号, 规范化档号)``，保序。"""
    found: list[tuple[int, str]] = []
    empty_streak = 0
    row = layout.first_data_row
    max_row = ws.max_row or 0
    hard_limit = max(max_row, layout.first_data_row) + _EMPTY_SPAN_STOP
    while row <= hard_limit:
        name = normalize_span_name(cell_display_value(ws, row, span_col, cached_ws))
        if name:
            found.append((row, name))
            empty_streak = 0
        else:
            empty_streak += 1
            if empty_streak >= _EMPTY_SPAN_STOP and row >= max(max_row, layout.first_data_row):
                break
        row += 1
    return found


def find_span_row(
    ws: Worksheet,
    layout: CrossingSheetLayout,
    span_col: int,
    span_name: str,
    cached_ws: Worksheet | None = None,
) -> int | None:
    """查找档号所在行；找不到返回 ``None``。"""
    target = normalize_span_name(span_name)
    if not target:
        return None
    for row, name in iter_span_rows(ws, layout, span_col, cached_ws):
        if name == target:
            return row
    return None


def next_append_row(
    ws: Worksheet,
    layout: CrossingSheetLayout,
    span_col: int,
    cached_ws: Worksheet | None = None,
) -> int:
    """新档号应写入的行：紧挨最后一个非空档号，至少是首个数据行。"""
    rows = iter_span_rows(ws, layout, span_col, cached_ws)
    if not rows:
        return layout.first_data_row
    return rows[-1][0] + 1


def _used_column_count(ws: Worksheet, row: int) -> int:
    """该行需要扫描的列数；``max_column`` 缺失时向右探到连续空列为止。"""
    declared = ws.max_column or 0
    if declared > 0:
        return declared
    last = 0
    empty = 0
    col = 1
    while empty < 8 and col <= 2048:
        if normalize_header_text(cell_raw_value(ws, row, col)):
            last = col
            empty = 0
        else:
            empty += 1
        col += 1
    return max(last, 1)


def _merge_origin(ws: Worksheet, row: int, col: int) -> tuple[int, int] | None:
    ranges = getattr(ws, "merged_cells", None)
    if ranges is None:
        return None
    for merged in ranges.ranges:
        if merged.min_row <= row <= merged.max_row and merged.min_col <= col <= merged.max_col:
            return int(merged.min_row), int(merged.min_col)
    return None


def _is_formula(value: Any) -> bool:
    return isinstance(value, str) and value.startswith("=")


__all__ = [
    "CrossingSheetLayout",
    "HEADER_SCAN_ROWS",
    "cell_display_value",
    "cell_raw_value",
    "find_sheet_name",
    "find_span_row",
    "header_map_on_row",
    "iter_span_rows",
    "next_append_row",
    "normalize_header_text",
    "normalize_span_name",
    "resolve_sheet_layout",
]
