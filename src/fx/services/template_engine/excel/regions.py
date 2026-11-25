"""区域扩展：把 ``{% for x in 列表 %}`` 与 ``{% endfor %}`` 之间的行按数据条数复制。

Excel 没有 Word 那种「表格行」概念，所以区域只能按**行**圈定：

- ``for`` 标记独占某行，``endfor`` 在**其下方**独立一行 → 两者之间的行为循环体；
- ``for`` 与 ``endfor`` 写在同一个单元格里 → 内联循环，交给文本替换，不扩展行。

复制必须显式完成，因为 ``openpyxl`` 的行级操作**不会**替调用方兜底（均已实测确认）：

- ``insert_rows`` 不继承样式、不迁移行高与合并区域；
- ``insert_rows`` / ``delete_rows`` 都**不修正公式引用**，删掉一行后 ``=SUM(B2:B2)``
  仍指向 ``B2``，而数据可能已经上移。

因此本模块在每次行级操作后都显式修补公式引用，否则成品里的公式会错位。

**关于汇总范围**：本模块只保证公式**跟着行号平移**（``=C2*D2`` 复制到第 3 行变 ``=C3*D3``），
**不推断用户想汇总多少行**。合计行该写多大范围由模板作者决定——写成 ``=SUM(E2:E100)``
这类留足余量的范围即可自然覆盖扩展后的所有明细行。自动猜测范围在跨公司、跨表格的
真实模板里必然覆盖不全，稳定可预期的行为比"看起来更聪明"更重要。
"""

from __future__ import annotations

import re
from copy import copy
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any

from loguru import logger
from openpyxl.cell.cell import MergedCell
from openpyxl.formula.translate import Translator
from openpyxl.utils import get_column_letter
from openpyxl.worksheet.cell_range import CellRange

from fx.services.template_engine.excel.cells import EXPRESSION_RE

if TYPE_CHECKING:  # pragma: no cover - 仅用于类型标注
    from openpyxl.worksheet.worksheet import Worksheet

# ``{% for 变量 in 集合 %}``：只认这种最简形式，复杂写法留给内联循环。
_FOR_RE = re.compile(r"\{%-?\s*for\s+([A-Za-z_]\w*)\s+in\s+(.+?)\s*-?%\}", re.DOTALL)
_ENDFOR_RE = re.compile(r"\{%-?\s*endfor\s*-?%\}", re.DOTALL)


@dataclass(frozen=True, slots=True)
class LoopRegion:
    """一段纵向循环区域：模板行区间 + 循环绑定。"""

    marker_row: int
    """``for`` 标记所在行（1 基）。该行可能同时含语句与首个数据单元格。"""

    end_marker_row: int
    """``endfor`` 标记所在行（1 基，独占该行）。"""

    variable_name: str
    """循环变量名。"""

    iterable_expression: str
    """集合表达式原文（如 ``明细``）。"""

    @property
    def body_start(self) -> int:
        """循环体首行：从 ``for`` 标记行本身开始（该行的其它单元格即首个数据行）。"""
        return self.marker_row

    @property
    def body_end(self) -> int:
        """循环体末行：``endfor`` 标记行的上一行。"""
        return self.end_marker_row - 1

    @property
    def body_row_count(self) -> int:
        """循环体行数；0 表示标记相邻、没有可复制的模板行。"""
        return max(self.body_end - self.body_start + 1, 0)


@dataclass
class RegionRenderResult:
    """一次区域扩展的结果统计。"""

    expanded_regions: int = 0
    inserted_rows: int = 0
    net_row_delta: int = 0
    """本次扩展让工作表总行数变化了多少（含删除的两行标记）。"""

    notes: list[str] = field(default_factory=list)

    row_items: dict[int, tuple[str, Any]] = field(default_factory=dict)
    """成品中的行号 → ``(循环变量名, 该项数据)``，供填充阶段绑定上下文。"""


def _row_marker(sheet: Worksheet, row: int) -> tuple[str, re.Match[str] | None] | None:
    """
    判断某行是否为循环标记行。

    返回 ``("for", match)`` / ``("endfor", None)``；不是标记行时返回 ``None``。

    判定贴近真实模板写法：``for`` 标记与首个数据单元格**常写成同一行**
    （``A2="{% for %}"``、``B2="{{ it.x }}"``），因此不要求整行只有语句块，
    只要求 ``for`` 所在单元格除该语句外没有其它文字。

    同格同时出现 ``for`` 与 ``endfor`` 视为内联循环，不构成纵向区域。
    """
    for_match: re.Match[str] | None = None
    endfor_match: re.Match[str] | None = None
    has_expression = False

    for cell in sheet[row]:
        value = cell.value
        if not isinstance(value, str) or not value.strip():
            continue
        inline_for = _FOR_RE.search(value)
        if inline_for is not None:
            closed_inline = _ENDFOR_RE.search(value[inline_for.end() :]) is not None
            extra_text = (
                value[: inline_for.start()].strip() or value[inline_for.end() :].strip()
            )
            if not closed_inline and not extra_text and for_match is None:
                for_match = inline_for
                continue
            return None
        if _ENDFOR_RE.search(value) is not None and not _ENDFOR_RE.sub("", value).strip():
            if endfor_match is None:
                endfor_match = _ENDFOR_RE.search(value)
                continue
            return None
        if EXPRESSION_RE.search(value) is not None:
            has_expression = True

    if for_match is not None and endfor_match is not None:
        return None  # 同一行既开又闭，非纵向区域
    if for_match is not None:
        return "for", for_match
    if endfor_match is not None and not has_expression:
        return "endfor", endfor_match
    return None


def find_loop_regions(sheet: Worksheet) -> list[LoopRegion]:
    """
    扫出工作表内的纵向循环区域，按出现顺序返回。

    支持嵌套：外层与内层的 ``for``/``endfor`` 各自配平。未闭合的 ``for``
    记警告后忽略，交由渲染阶段按普通表达式处理。
    """
    regions: list[LoopRegion] = []
    stack: list[tuple[int, str, str]] = []

    for row_index in range(1, sheet.max_row + 1):
        marker = _row_marker(sheet, row_index)
        if marker is None:
            continue
        kind, match = marker
        if kind == "for":
            assert match is not None
            stack.append((row_index, match.group(1), match.group(2).strip()))
            continue
        if not stack:
            logger.warning("Excel 模板出现多余的 endfor: 行={}", row_index)
            continue
        marker_row, variable_name, iterable = stack.pop()
        regions.append(
            LoopRegion(
                marker_row=marker_row,
                end_marker_row=row_index,
                variable_name=variable_name,
                iterable_expression=iterable,
            )
        )

    for marker_row, variable_name, iterable in stack:
        logger.warning(
            "Excel 模板存在未闭合的 for 循环: 行={} 变量={} 集合={}",
            marker_row,
            variable_name,
            iterable,
        )
    return regions


def snapshot_formulas(sheet: Worksheet) -> dict[tuple[int, int], str]:
    """记录当前所有公式单元格的 ``(行, 列) → 公式``，用于行级操作后重建引用。"""
    formulas: dict[tuple[int, int], str] = {}
    for row in sheet.iter_rows():
        for cell in row:
            if isinstance(cell, MergedCell):
                continue
            value = cell.value
            if isinstance(value, str) and value.startswith("="):
                formulas[(cell.row, cell.column)] = value
    return formulas


def restore_formulas_after_row_shift(
    sheet: Worksheet,
    formulas: dict[tuple[int, int], str],
    *,
    start_row: int,
    removed_rows: int = 0,
    inserted_rows: int = 0,
    inserted_at: int | None = None,
) -> None:
    """
    按一次行级操作重建公式引用。

    :param start_row: 受影响的起始行；该行之前的公式不受影响。
    :param removed_rows: 从 ``start_row`` 起删掉的行数。
    :param inserted_rows: 在 ``inserted_at`` 处插入的行数。
    :param inserted_at: 插入点行号（插入后该行号为第一行新行）；``None`` 表示本次没插入。
    """
    for (row, column), formula in formulas.items():
        if removed_rows and start_row <= row < start_row + removed_rows:
            continue  # 该公式所在行已被删除
        # 先算出公式自身的新位置
        new_row = row
        if removed_rows and row >= start_row + removed_rows:
            new_row -= removed_rows
        if inserted_rows and inserted_at is not None and row >= inserted_at:
            new_row += inserted_rows
        if new_row < 1:
            continue
        cell = sheet.cell(row=new_row, column=column)
        if isinstance(cell, MergedCell):
            continue
        cell.value = adjust_formula_rows(
            formula,
            start_row=start_row,
            removed_rows=removed_rows,
            inserted_rows=inserted_rows,
            inserted_at=inserted_at,
        )


def clone_row(source: Worksheet, src_row: int, dst_row: int, max_column: int) -> None:
    """
    把 ``src_row`` 的单元格样式与行高复制到 ``dst_row``。

    ``openpyxl`` 的 ``insert_rows`` 不做这件事（实测新行的字体/边框/填充/行高全为空），
    所以必须显式复制 ``_style``：它只复制样式索引，比复制整个样式代理对象省内存。
    """
    for column in range(1, max_column + 1):
        src_cell = source.cell(row=src_row, column=column)
        dst_cell = source.cell(row=dst_row, column=column)
        if isinstance(dst_cell, MergedCell):
            continue
        if src_cell.has_style:
            dst_cell._style = copy(src_cell._style)
    src_height = source.row_dimensions[src_row].height
    if src_height is not None:
        source.row_dimensions[dst_row].height = src_height


def _merged_ranges_spanning(sheet: Worksheet, start_row: int) -> list[CellRange]:
    """取出起点行号不小于 ``start_row`` 的全部合并区间。"""
    ranges: list[CellRange] = []
    for merged in list(sheet.merged_cells.ranges):
        cell_range = CellRange(str(merged))
        if cell_range.min_row >= start_row:
            ranges.append(cell_range)
    return ranges


def _merged_ranges_within(sheet: Worksheet, start_row: int, end_row: int) -> list[CellRange]:
    """取出完全落在 ``[start_row, end_row]`` 内的合并区间。"""
    found: list[CellRange] = []
    for merged in list(sheet.merged_cells.ranges):
        cell_range = CellRange(str(merged))
        if cell_range.min_row >= start_row and cell_range.max_row <= end_row:
            found.append(cell_range)
    return found


def _drop_merged_touching(sheet: Worksheet, start_row: int, end_row: int) -> None:
    """解除起点行落进 ``[start_row, end_row]`` 的合并区域（对应行即将被删除）。"""
    for merged in list(sheet.merged_cells.ranges):
        cell_range = CellRange(str(merged))
        if start_row <= cell_range.min_row <= end_row:
            sheet.unmerge_cells(str(cell_range))


def _snapshot_row_heights(sheet: Worksheet) -> dict[int, float | None]:
    """记录所有显式设置了行高的行号 → 行高。"""
    return {
        index: dimension.height
        for index, dimension in sheet.row_dimensions.items()
        if dimension.height is not None
    }


def _restore_row_heights_after_shift(
    sheet: Worksheet,
    heights: dict[int, float | None],
    *,
    start_row: int,
    removed_rows: int = 0,
    inserted_rows: int = 0,
    inserted_at: int | None = None,
) -> None:
    """按一次行级操作重新安置行高；``openpyxl`` 的行级操作不会自动搬移它们。"""
    for row, height in heights.items():
        if height is None:
            continue
        if removed_rows and start_row <= row < start_row + removed_rows:
            continue
        new_row = row - removed_rows if removed_rows and row >= start_row else row
        if inserted_rows and inserted_at is not None and row >= inserted_at:
            new_row += inserted_rows
        if new_row < 1:
            continue
        sheet.row_dimensions[new_row].height = height


def delete_rows(sheet: Worksheet, start_row: int, amount: int) -> None:
    """删除若干行，并同步修正合并区域、行高与公式引用。"""
    if amount <= 0:
        return
    formulas = snapshot_formulas(sheet)
    heights = _snapshot_row_heights(sheet)
    _drop_merged_touching(sheet, start_row, start_row + amount - 1)
    sheet.delete_rows(start_row, amount=amount)
    restore_formulas_after_row_shift(
        sheet,
        formulas,
        start_row=start_row,
        removed_rows=amount,
    )
    _restore_row_heights_after_shift(
        sheet,
        heights,
        start_row=start_row,
        removed_rows=amount,
    )


def insert_rows(sheet: Worksheet, at_row: int, amount: int) -> None:
    """在 ``at_row`` 之前插入若干空行，并同步下移合并区域、行高与公式引用。"""
    if amount <= 0:
        return
    formulas = snapshot_formulas(sheet)
    heights = _snapshot_row_heights(sheet)
    affected = _merged_ranges_spanning(sheet, at_row)
    for cell_range in affected:
        sheet.unmerge_cells(str(cell_range))
    sheet.insert_rows(at_row, amount=amount)
    for cell_range in affected:
        sheet.merge_cells(
            start_row=cell_range.min_row + amount,
            start_column=cell_range.min_col,
            end_row=cell_range.max_row + amount,
            end_column=cell_range.max_col,
        )
    restore_formulas_after_row_shift(
        sheet,
        formulas,
        start_row=at_row,
        inserted_rows=amount,
        inserted_at=at_row,
    )
    _restore_row_heights_after_shift(
        sheet,
        heights,
        start_row=at_row,
        inserted_rows=amount,
        inserted_at=at_row,
    )


def _copy_merged_offsets(
    sheet: Worksheet,
    ranges: list[CellRange],
    src_origin_row: int,
    dst_origin_row: int,
) -> None:
    """把一组合并区间按整块行偏移复制一份。"""
    offset = dst_origin_row - src_origin_row
    if offset == 0:
        return
    for cell_range in ranges:
        sheet.merge_cells(
            start_row=cell_range.min_row + offset,
            start_column=cell_range.min_col,
            end_row=cell_range.max_row + offset,
            end_column=cell_range.max_col,
        )


# 公式中的单元格引用（可带 $）：逐段调整行号。
_CELL_REF_RE = re.compile(
    r"(?<![A-Za-z0-9_])(\$?)([A-Z]{1,3})(\$?)(\d+)(?![0-9])"
)


def adjust_formula_rows(
    formula: str,
    *,
    start_row: int,
    removed_rows: int = 0,
    inserted_rows: int = 0,
    inserted_at: int | None = None,
) -> str:
    """
    按一次行级操作调整公式里的**行号引用**。

    行删除 / 插入的正确语义与「整块复制」不同，不能用 ``Translator``：

    - 删除 ``[start_row, start_row + removed_rows)`` 后，指向该区间**之后**的引用
      上移 ``removed_rows``，指向区间之前的引用保持不变；
    - 在 ``inserted_at`` 之前插入 ``inserted_rows`` 行后，指向该位置**及之后**
      的引用下移 ``inserted_rows``。

    列号不受行级操作影响，因此只改行号，保留 ``$`` 与列字母原样。
    """
    if removed_rows == 0 and inserted_rows == 0:
        return formula

    def shift(row: int) -> int:
        new_row = row
        if removed_rows:
            if row >= start_row + removed_rows:
                new_row -= removed_rows
            elif row >= start_row:
                new_row = start_row  # 引用被删行：收敛到删除位置，避免指向不存在的行
        if inserted_rows and inserted_at is not None and row >= inserted_at:
            new_row += inserted_rows
        return max(new_row, 1)

    def repl(match: re.Match[str]) -> str:
        row = int(match.group(4))
        return f"{match.group(1)}{match.group(2)}{match.group(3)}{shift(row)}"

    return _CELL_REF_RE.sub(repl, formula)


def _clear_marker_cells(sheet: Worksheet, row: int, kind: str) -> None:
    """清空标记行里的语句单元格（保留行本身，因为该行可能同时承载数据）。"""
    pattern = _FOR_RE if kind == "for" else _ENDFOR_RE
    for cell in sheet[row]:
        value = cell.value
        if isinstance(value, str) and pattern.search(value) is not None:
            if isinstance(cell, MergedCell):
                continue
            cell.value = None


def expand_region(
    sheet: Worksheet,
    region: LoopRegion,
    items: list[Any],
) -> RegionRenderResult:
    """
    按 ``items`` 把循环体复制到位，并清除两处标记语句。

    行结构约定（贴近真实模板）：

    - ``for`` 标记常与首个数据行同处一行 → 只清空该单元格，**不删行**；
    - ``endfor`` 独占一行 → 清空后删除该行。

    执行顺序：先把循环体整理为连续区块并删掉 endfor 行，再在其后插入空行，
    最后逐份复制内容、样式、行高、公式与合并区间。行级操作统一走
    :func:`delete_rows` / :func:`insert_rows`，因此公式引用与行高始终正确。

    返回值中的 ``row_items`` 给出「成品行号 → 该行应绑定的循环项」。
    """
    result = RegionRenderResult()
    result.expanded_regions = 1
    max_column = sheet.max_column
    body_rows = region.body_row_count
    item_count = len(items)

    # 先清掉 for 语句（同行的数据单元格保留），再删掉 endfor 整行。
    _clear_marker_cells(sheet, region.marker_row, "for")
    delete_rows(sheet, region.end_marker_row, 1)
    result.net_row_delta = -1
    body_start = region.body_start
    body_end = body_start + body_rows - 1

    if item_count <= 0:
        delete_rows(sheet, body_start, body_rows)
        result.net_row_delta -= body_rows
        result.notes.append(f"第 {region.marker_row} 行的循环集合为空，已移除模板行")
        return result

    template_values: dict[int, list[Any]] = {
        row: [sheet.cell(row=row, column=col).value for col in range(1, max_column + 1)]
        for row in range(body_start, body_end + 1)
    }
    template_heights: dict[int, float | None] = {
        row: sheet.row_dimensions[row].height for row in range(body_start, body_end + 1)
    }
    template_merges: list[CellRange] = _merged_ranges_within(sheet, body_start, body_end)

    extra_rows = body_rows * (item_count - 1)
    if extra_rows > 0:
        insert_rows(sheet, body_end + 1, extra_rows)
        result.inserted_rows = extra_rows
        result.net_row_delta += extra_rows

    for index, item in enumerate(items):
        dst_start = body_start + index * body_rows
        for local_row in range(body_rows):
            src_row = body_start + local_row
            dst_row = dst_start + local_row
            if index > 0:
                clone_row(sheet, src_row, dst_row, max_column)
                height = template_heights[src_row]
                if height is not None:
                    sheet.row_dimensions[dst_row].height = height
                for column in range(1, max_column + 1):
                    dst_cell = sheet.cell(row=dst_row, column=column)
                    if isinstance(dst_cell, MergedCell):
                        continue
                    dst_cell.value = template_values[src_row][column - 1]
                    _translate_one_formula(sheet, src_row, dst_row, column)
            result.row_items[dst_row] = (region.variable_name, item)
        if index > 0:
            _copy_merged_offsets(sheet, template_merges, body_start, dst_start)

    return result


def _translate_one_formula(sheet: Worksheet, src_row: int, dst_row: int, column: int) -> None:
    """把单个单元格的公式从 ``src_row`` 平移到 ``dst_row``。"""
    dst_cell = sheet.cell(row=dst_row, column=column)
    value = dst_cell.value
    if not isinstance(value, str) or not value.startswith("=") or src_row == dst_row:
        return
    origin = f"{get_column_letter(column)}{src_row}"
    try:
        dst_cell.value = Translator(value, origin=origin).translate_formula(dst_cell.coordinate)
    except Exception as exc:  # noqa: BLE001
        logger.debug(
            "公式平移失败，保持原样: {} -> {} formula={!r} 错误={}",
            origin,
            dst_cell.coordinate,
            value,
            exc,
        )


def expand_regions(
    sheet: Worksheet,
    plans: list[tuple[LoopRegion, list[Any]]],
) -> RegionRenderResult:
    """
    批量扩展多个区域，**自下而上**处理，使尚未处理区域的行号保持有效。

    自下而上意味着：后处理（行号更小）的区域一旦改变行数，已处理的区域会整体
    上下平移 ``net_row_delta`` 行，因此需要同步修正已记录的行绑定。
    """
    total = RegionRenderResult()
    ordered = sorted(plans, key=lambda pair: pair[0].marker_row, reverse=True)
    for region, items in ordered:
        result = expand_region(sheet, region, items)
        total.expanded_regions += result.expanded_regions
        total.inserted_rows += result.inserted_rows
        total.notes.extend(result.notes)
        # 本区域位于已处理区域上方，其行数变化会让后者的成品行号整体平移。
        delta = result.net_row_delta
        if delta:
            total.row_items = {
                (row + delta if row >= region.marker_row else row): binding
                for row, binding in total.row_items.items()
            }
        total.row_items.update(result.row_items)
    return total


__all__ = [
    "LoopRegion",
    "RegionRenderResult",
    "clone_row",
    "delete_rows",
    "expand_region",
    "expand_regions",
    "find_loop_regions",
    "insert_rows",
    "restore_formulas_after_row_shift",
    "snapshot_formulas",
]
