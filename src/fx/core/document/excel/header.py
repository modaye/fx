"""表头布局识别：多行合并标题 + 列名行，带按字节哈希的缓存。

同一份 Workbook 字节在预览、变量求解、批量生成里会被反复询问表头位置，
识别又要扫合并区，所以这里缓存 ``ExcelHeaderLayout``。
"""

from __future__ import annotations

from dataclasses import dataclass
from io import BytesIO
from loguru import logger
from openpyxl.utils import get_column_letter
from typing import Any
import hashlib
import openpyxl
import pandas as pd

from fx.core.document.excel.text import excel_cell_text


@dataclass(frozen=True, slots=True)
class ExcelHeaderLayout:
    """工作表表头区域：可含多行合并标题 + 末行列名。"""

    header_rows_0based: tuple[int, ...]
    flat_column_names: tuple[str, ...]

    @property
    def last_header_row_0based(self) -> int:
        return self.header_rows_0based[-1]

    @property
    def first_data_row_1based(self) -> int:
        return self.last_header_row_0based + 2


def _excel_merged_value_grid(
    ws: openpyxl.worksheet.worksheet.Worksheet,
    *,
    nrows: int,
    ncols: int,
) -> list[list[str]]:
    """
    构建含合并格填充值的前 ``nrows`` 行网格（0-based 行下标）。

    合并区域只登记与扫描窗口相交的单元格，避免按「每个单元格 × 全部合并」重复扫描。
    """
    origin_at: dict[tuple[int, int], tuple[int, int]] = {}
    for merged in ws.merged_cells.ranges:
        if merged.min_row > nrows or merged.min_col > ncols:
            continue
        r_hi = min(int(merged.max_row), nrows)
        c_hi = min(int(merged.max_col), ncols)
        origin = (int(merged.min_row), int(merged.min_col))
        for r in range(int(merged.min_row), r_hi + 1):
            for c in range(int(merged.min_col), c_hi + 1):
                origin_at[(r, c)] = origin
    cache: dict[tuple[int, int], str] = {}

    def display(row_1based: int, col_1based: int) -> str:
        src = origin_at.get((row_1based, col_1based), (row_1based, col_1based))
        cached = cache.get(src)
        if cached is None:
            cached = excel_cell_text(ws.cell(src[0], src[1]).value)
            cache[src] = cached
        return cached

    return [[display(r, c) for c in range(1, ncols + 1)] for r in range(1, nrows + 1)]


def _row_nonempty_count(row: list[str]) -> int:
    return sum(1 for v in row if v.strip())


def _header_last_row_from_merges(
    ws: openpyxl.worksheet.worksheet.Worksheet,
    *,
    limit_1based: int,
) -> tuple[int, list[str]]:
    """
    表头范围：默认只有第 1 行。

    仅当合并区域从第 1 行向下跨行时，把表头延伸到该合并块的末行。
    不看单元格文案多少；同一行内的横向合并不增加表头行数。
    不从第 1 行起的合并（例如数据区纵向合并）不参与。
    """
    last = 1
    described: list[str] = []
    for merged in ws.merged_cells.ranges:
        if merged.min_row != 1 or merged.max_row <= merged.min_row:
            continue
        described.append(_format_merge_range(merged))
        end = min(int(merged.max_row), limit_1based)
        if end > last:
            last = end
    return last, described


def _format_merge_range(m: openpyxl.worksheet.merge.MergedCellRange) -> str:
    """将合并区域格式化为可读区间与类型（横向/纵向/块）。"""
    start = f"{get_column_letter(m.min_col)}{m.min_row}"
    end = f"{get_column_letter(m.max_col)}{m.max_row}"
    if m.min_row == m.max_row:
        kind = "横向"
    elif m.min_col == m.max_col:
        kind = "纵向"
    else:
        kind = "块"
    return f"{start}:{end}({kind})"


def _merged_ranges_touching_row(
    ws: openpyxl.worksheet.worksheet.Worksheet,
    row_1based: int,
) -> list[str]:
    """列出与指定 Excel 行相交的全部合并区域描述。"""
    return [
        _format_merge_range(m)
        for m in ws.merged_cells.ranges
        if m.min_row <= row_1based <= m.max_row
    ]


def _summarize_excel_row_for_header_log(
    ws: openpyxl.worksheet.worksheet.Worksheet,
    row_1based: int,
    grid_row: list[str],
) -> str:
    """单行表头特征摘要，便于对照 Excel 排查误判。"""
    nonempty = _row_nonempty_count(grid_row)
    preview_vals = [v for v in grid_row if v.strip()][:6]
    merges = _merged_ranges_touching_row(ws, row_1based)
    merge_part = "、".join(merges) if merges else "无"
    return (
        f"行{row_1based}: 非空列={nonempty}, 合并格=[{merge_part}], 可见值预览={preview_vals!r}"
    )


def _log_excel_header_detection_decisions(
    sheet_name: str,
    ws: openpyxl.worksheet.worksheet.Worksheet,
    grid: list[list[str]],
    nonempty: list[int],
    header_rows: tuple[int, ...],
    flat_names: tuple[str, ...],
    *,
    continuation_decisions: list[str],
) -> None:
    """输出多行表头判定的完整诊断日志，便于对照 Excel 排查误判。"""
    if len(header_rows) <= 1:
        return
    row_summaries = [
        _summarize_excel_row_for_header_log(ws, h + 1, grid[h]) for h in header_rows
    ]
    lines = [
        f"[excel] 表头检测 sheet={sheet_name!r} 判定为多行表头: "
        f"共 {len(header_rows)} 行, Excel 行号 {[h + 1 for h in header_rows]}, "
        f"数据从第 {header_rows[-1] + 2} 行起, 展平列名数={len(flat_names)}",
        "延续判定（是否将下一行纳入表头区）:",
        *continuation_decisions,
        "纳入表头区的各行特征:",
        *[f"  {s}" for s in row_summaries],
        f"展平列名预览(前8列): {list(flat_names)[:8]}",
    ]
    logger.info("\n".join(lines))


def _flatten_excel_header_column_names(header_grid: list[list[str]]) -> list[str]:
    """将多行表头（含合并格已展开）合并为单列名，如 ``年度 / 部门 / 数量``。"""
    if not header_grid:
        return []
    ncols = len(header_grid[0])
    names: list[str] = []
    for c in range(ncols):
        parts: list[str] = []
        for row in header_grid:
            if c >= len(row):
                continue
            text = row[c].strip()
            if not text:
                continue
            if not parts or parts[-1] != text:
                parts.append(text)
        names.append(" / ".join(parts) if parts else f"列{c + 1}")
    return names


def _trim_trailing_empty_excel_columns(grid: list[list[str]]) -> list[list[str]]:
    """去掉右侧全空的列，避免 pandas 读出多余 ``Unnamed`` 列。"""
    if not grid:
        return grid
    ncols = len(grid[0])
    last = ncols
    while last > 0:
        if any(row[last - 1].strip() for row in grid if last - 1 < len(row)):
            break
        last -= 1
    if last == ncols:
        return grid
    return [row[:last] for row in grid]


# 同一工作簿字节 + 工作表名在一次预览流程中会被加载与 Goal Seek 等多处查询；缓存避免重复 openpyxl 解析。
_header_layout_cache: dict[tuple[bytes, str], ExcelHeaderLayout] = {}
_HEADER_LAYOUT_CACHE_MAX = 64


def header_layout_cache_key(data: bytes, sheet_name: str) -> tuple[bytes, str]:
    """表头布局缓存键：工作簿字节摘要 + 工作表名。"""
    return hashlib.sha256(data).digest(), sheet_name


def cached_header_layout(key: tuple[bytes, str]) -> ExcelHeaderLayout | None:
    return _header_layout_cache.get(key)


def remember_header_layout(key: tuple[bytes, str], layout: ExcelHeaderLayout) -> None:
    if len(_header_layout_cache) >= _HEADER_LAYOUT_CACHE_MAX:
        _header_layout_cache.clear()
    _header_layout_cache[key] = layout


def clear_excel_header_layout_cache() -> None:
    """工作簿字节变更后可选清空表头布局缓存（同内容哈希未变时通常不必调用）。"""
    _header_layout_cache.clear()


def _paint_merge_origins(
    grid: list[list[str]],
    merges: list[tuple[tuple[int, int], tuple[int, int]]],
) -> None:
    """把合并区域左上角文本填进扫描窗口内的空单元格。坐标为 0-based 闭区间。"""
    if not grid or not grid[0]:
        return
    n_rows = len(grid)
    n_cols = len(grid[0])
    for (r1, c1), (r2, c2) in merges:
        if r1 < 0 or c1 < 0 or r1 >= n_rows or c1 >= n_cols:
            continue
        origin = grid[r1][c1]
        if not origin:
            continue
        for r in range(r1, min(int(r2), n_rows - 1) + 1):
            row = grid[r]
            for c in range(c1, min(int(c2), n_cols - 1) + 1):
                if not row[c]:
                    row[c] = origin


def header_span_from_zero_based_merges(
    merges: list[tuple[tuple[int, int], tuple[int, int]]],
    *,
    limit_rows: int,
) -> tuple[int, int]:
    """
    表头末行（0-based）与自第 1 行向下的合并个数。

    只统计从第 1 行开始且向下跨行的合并。横向合并不增加表头行数。
    """
    last = 0
    count = 0
    if limit_rows < 1:
        return 0, 0
    for (r1, _c1), (r2, _c2) in merges:
        if r1 != 0 or r2 <= r1:
            continue
        count += 1
        end = min(int(r2), limit_rows - 1)
        if end > last:
            last = end
    return last, count


def _calamine_header_grid(sheet: Any, n_rows: int) -> list[list[str]]:
    """
    只读取表头所需的前几行。

    calamine 的 ``width`` 是已用区域宽度，``start`` 是已用区域左上角。
    左侧空列必须补上，否则第 256 列之后的表头会挤到第 1 列。
    """
    start = getattr(sheet, "start", None) or (0, 0)
    end = getattr(sheet, "end", None)
    origin_col = int(start[1]) if len(start) > 1 else 0
    if end is not None and len(end) > 1:
        width = int(end[1]) + 1
    else:
        width = origin_col + int(getattr(sheet, "width", 0) or 0)
    grid: list[list[str]] = []
    for index, row in enumerate(sheet.iter_rows()):
        if index >= n_rows:
            break
        texts = [""] * origin_col
        texts.extend(excel_cell_text(value) for value in row)
        if width > len(texts):
            texts.extend("" for _ in range(width - len(texts)))
        grid.append(texts[:width] if width else texts)
    if width <= 0:
        width = max((len(row) for row in grid), default=0)
    while len(grid) < n_rows:
        grid.append([""] * width)
    return grid


def _detect_excel_header_layout_calamine(
    data: bytes,
    sheet_name: str,
    *,
    max_scan_rows: int,
) -> ExcelHeaderLayout:
    """用 calamine 读取合并区域与表头行，避免 openpyxl 解析整本工作簿。"""
    from python_calamine import CalamineWorkbook

    book = CalamineWorkbook.from_filelike(BytesIO(data))
    try:
        if sheet_name not in book.sheet_names:
            return ExcelHeaderLayout(header_rows_0based=(0,), flat_column_names=())
        sheet = book.get_sheet_by_name(sheet_name)
        height = int(sheet.height or 0)
        if height < 1:
            return ExcelHeaderLayout(header_rows_0based=(0,), flat_column_names=())
        merges = list(sheet.merged_cell_ranges)
        limit_rows = min(height, max_scan_rows)
        header_end, span_count = header_span_from_zero_based_merges(merges, limit_rows=limit_rows)
        grid = _calamine_header_grid(sheet, header_end + 1)
        _paint_merge_origins(grid, merges)
        grid = _trim_trailing_empty_excel_columns(grid)
        if not grid:
            return ExcelHeaderLayout(header_rows_0based=(0,), flat_column_names=())
        header_rows = tuple(range(len(grid)))
        flat_names = tuple(_flatten_excel_header_column_names(grid))
        logger.info(
            "[excel] 表头检测 sheet={!r} 行={} 数据从第 {} 行起 列数={} 自第1行向下的合并={}",
            sheet_name,
            [row + 1 for row in header_rows],
            header_rows[-1] + 2,
            len(flat_names),
            span_count,
        )
        return ExcelHeaderLayout(header_rows_0based=header_rows, flat_column_names=flat_names)
    finally:
        book.close()


def _detect_excel_header_layout_uncached(
    data: bytes,
    sheet_name: str,
    *,
    max_scan_rows: int = 15,
) -> ExcelHeaderLayout:
    """执行一次表头扫描（无缓存）。宽表优先 calamine，失败再回退 openpyxl。"""
    try:
        return _detect_excel_header_layout_calamine(
            data,
            sheet_name,
            max_scan_rows=max_scan_rows,
        )
    except Exception as exc:  # noqa: BLE001
        logger.debug("calamine 表头检测失败，回退 openpyxl: {}", exc)
    return _detect_excel_header_layout_openpyxl(data, sheet_name, max_scan_rows=max_scan_rows)


def _detect_excel_header_layout_openpyxl(
    data: bytes,
    sheet_name: str,
    *,
    max_scan_rows: int = 15,
) -> ExcelHeaderLayout:
    """openpyxl 表头扫描，供 calamine 无法读取的工作簿回退。"""
    bio = BytesIO(data)
    wb = openpyxl.load_workbook(bio, read_only=False, data_only=True)
    try:
        if sheet_name not in wb.sheetnames:
            return ExcelHeaderLayout(header_rows_0based=(0,), flat_column_names=())
        ws = wb[sheet_name]
        total_rows = ws.max_row or 1
        total_cols = ws.max_column or 1
        if total_rows < 1:
            return ExcelHeaderLayout(header_rows_0based=(0,), flat_column_names=())
        scan_rows = min(total_rows, max_scan_rows)
        scan_cols = total_cols
        grid = _excel_merged_value_grid(ws, nrows=scan_rows, ncols=scan_cols)
        grid = _trim_trailing_empty_excel_columns(grid)
        if not grid:
            return ExcelHeaderLayout(header_rows_0based=(0,), flat_column_names=())
        nonempty = [_row_nonempty_count(row) for row in grid]
        header_last_1based, spanning_merges = _header_last_row_from_merges(
            ws,
            limit_1based=len(grid),
        )
        header_end = header_last_1based - 1
        if spanning_merges:
            continuation_decisions = [
                "  默认第 1 行为表头；以下自第 1 行向下的合并把表头延伸到合并末行，"
                "不根据文案种类下推:",
                f"  {spanning_merges}",
                f"  表头止于第 {header_last_1based} 行",
            ]
        else:
            continuation_decisions = [
                "  没有自第 1 行向下的合并，表头只有第 1 行",
            ]
        header_rows = tuple(range(0, header_end + 1))
        header_grid = grid[: header_end + 1]
        flat_names = tuple(_flatten_excel_header_column_names(header_grid))
        _log_excel_header_detection_decisions(
            sheet_name,
            ws,
            grid,
            nonempty,
            header_rows,
            flat_names,
            continuation_decisions=continuation_decisions,
        )
        if len(header_rows) == 1 and _merged_ranges_touching_row(ws, 1):
            logger.debug(
                "[excel] 单行表头但第1行含合并格 sheet={!r} {}",
                sheet_name,
                _summarize_excel_row_for_header_log(ws, 1, grid[0]),
            )
        return ExcelHeaderLayout(header_rows_0based=header_rows, flat_column_names=flat_names)
    finally:
        wb.close()
        bio.close()


def detect_excel_header_layout(data: bytes, sheet_name: str, *, max_scan_rows: int = 15) -> ExcelHeaderLayout:
    """
    检测表头区域并生成展平列名。

    默认只把第 1 行当作表头。自第 1 行向下跨行的合并单元格会把表头延伸到合并末行。
    同一行内的横向合并、以及单元格文案种类多少，都不增加表头行数。

    数据区以 ``header=None`` + ``skiprows`` 读取，列名使用合并后的 ``flat_column_names``。
    相同 ``data`` 与 ``sheet_name`` 在一次会话内命中内存缓存，避免预览加载与 Goal Seek 重复解析。
    """
    key = header_layout_cache_key(data, sheet_name)
    cached = cached_header_layout(key)
    if cached is not None:
        return cached
    layout = _detect_excel_header_layout_uncached(data, sheet_name, max_scan_rows=max_scan_rows)
    remember_header_layout(key, layout)
    return layout


def detect_excel_header_row_0based(data: bytes, sheet_name: str) -> int:
    """末列表头行（0-based）；供 Goal Seek 等读取列名字符串。"""
    return detect_excel_header_layout(data, sheet_name).last_header_row_0based


def layout_from_string_frame(
    raw: pd.DataFrame,
    merges: list[tuple[tuple[int, int], tuple[int, int]]],
    sheet_name: str,
    *,
    max_scan_rows: int = 15,
) -> ExcelHeaderLayout:
    """用已经读入的文本行和合并区域生成表头布局。不再为表头单独解析工作簿。"""
    if raw.empty and not len(raw.columns):
        return ExcelHeaderLayout(header_rows_0based=(0,), flat_column_names=())
    limit = min(len(raw), max_scan_rows) if len(raw) else 1
    header_end, span_count = header_span_from_zero_based_merges(merges, limit_rows=max(limit, 1))
    if len(raw) == 0:
        header_end = 0
    elif header_end >= len(raw):
        header_end = len(raw) - 1
    grid = [[excel_cell_text(value) for value in raw.iloc[index].tolist()] for index in range(header_end + 1)]
    width = max((len(row) for row in grid), default=0)
    grid = [row + [""] * (width - len(row)) for row in grid]
    _paint_merge_origins(grid, merges)
    grid = _trim_trailing_empty_excel_columns(grid)
    if not grid:
        return ExcelHeaderLayout(header_rows_0based=(0,), flat_column_names=())
    header_rows = tuple(range(len(grid)))
    flat_names = tuple(_flatten_excel_header_column_names(grid))
    logger.info(
        "[excel] 表头检测 sheet={!r} 行={} 数据从第 {} 行起 列数={} 自第1行向下的合并={}",
        sheet_name,
        [row + 1 for row in header_rows],
        header_rows[-1] + 2,
        len(flat_names),
        span_count,
    )
    return ExcelHeaderLayout(header_rows_0based=header_rows, flat_column_names=flat_names)
