"""Excel 模板引擎：把 xlsx 模板渲染成成品工作簿，保留原有格式与对象。

设计要点（均针对实测发现的 ``openpyxl`` 行为）：

1. **只改单元格值，不重建工作簿**：图表、条件格式、批注、数据验证、冻结窗格、
   页眉页脚等对象原样保留——这些在 ``xltpl`` 里会被静默丢弃；
2. **写回前还原类型**：数据表全是字符串，必须按目标单元格的格式还原成数字/日期，
   否则金额变文本、无法求和（见 :mod:`.values`）；
3. **区域扩展显式复制**：``insert_rows`` 不继承样式、不搬行高与合并区域、
   不修正公式引用，这些都需手工处理（见 :mod:`.regions`）。
"""

from __future__ import annotations

import re
import uuid
from dataclasses import dataclass, field
from io import BytesIO
from pathlib import Path
from typing import Any
from zipfile import BadZipFile

from jinja2 import Environment, StrictUndefined, Undefined
from jinja2.exceptions import TemplateError, UndefinedError
from loguru import logger
from openpyxl import load_workbook
from openpyxl.cell.cell import MergedCell
from openpyxl.worksheet.worksheet import Worksheet

from fx.services.template_engine.base import TemplateFormat
from fx.services.template_engine.excel.cells import (
    EXPRESSION_RE,
    build_variable_source,
    extract_jinja_variables,
    iter_cell_expressions,
)
from fx.services.template_engine.excel.regions import (
    LoopRegion,
    expand_regions,
    find_loop_regions,
)
from fx.services.template_engine.excel.values import (
    CellTypeHint,
    CellValueCoercer,
    parse_cell_reference,
)

# 单元格内只含一个纯表达式（无静态文本）时，可直接替换成对应类型的值。
_PURE_EXPRESSION_RE = re.compile(r"^\s*\{\{\s*(.+?)\s*\}\}\s*$", re.DOTALL)


@dataclass
class ExcelRenderStats:
    """一次渲染的统计信息，供日志与调试使用。"""

    replaced_cells: int = 0
    expanded_regions: int = 0
    inserted_rows: int = 0
    skipped_expressions: list[str] = field(default_factory=list)


class ExcelTemplateEngine:
    """
    xlsx 模板渲染器。

    同一实例可服务一整批生成（每行一次 :meth:`render_document`），
    模板的「表达式布局」按文件指纹缓存，避免每行重新扫描单元格。
    """

    def __init__(self, coercer: CellValueCoercer | None = None) -> None:
        self._coercer = coercer or CellValueCoercer()
        # ``StrictUndefined``：数据表缺列时立刻报错，而不是静默写入空字符串。
        # 批量生成里静默留空比失败更危险——用户会拿到一份看起来正常但缺数据的文件。
        self._jinja = Environment(autoescape=False, undefined=StrictUndefined)
        # 模板路径 → (文件指纹, 变量名集合)，用于变量提取的复用。
        self._variable_cache: dict[str, tuple[tuple[int, int], frozenset[str]]] = {}

    @property
    def template_format(self) -> TemplateFormat:
        return TemplateFormat.EXCEL

    # ------------------------------------------------------------------ 变量提取

    def extract_variables(self, template_path: Path) -> set[str]:
        """返回模板引用的占位符名集合（供批量生成前与数据列比对）。"""
        resolved = template_path.resolve()
        stat = resolved.stat()
        fingerprint = (stat.st_mtime_ns, stat.st_size)
        cache_key = str(resolved)
        cached = self._variable_cache.get(cache_key)
        if cached is not None and cached[0] == fingerprint:
            return set(cached[1])

        workbook = load_workbook(BytesIO(resolved.read_bytes()), data_only=False)
        try:
            pairs: list[tuple[str, str]] = []
            for sheet in workbook.worksheets:
                for cell in iter_cell_expressions(sheet):
                    pairs.append((cell.coordinate, cell.text))
        finally:
            workbook.close()

        variables = frozenset(extract_jinja_variables(build_variable_source(pairs)))
        self._variable_cache[cache_key] = (fingerprint, variables)
        return set(variables)

    # ------------------------------------------------------------------ 渲染

    def render_document(
        self,
        template_path: Path,
        context: dict[str, Any],
        output_path: Path,
    ) -> None:
        """按上下文渲染一份 xlsx 到 ``output_path``。"""
        data = Path(template_path).read_bytes()
        rendered = self.render_bytes(data, context)
        output_path.parent.mkdir(parents=True, exist_ok=True)
        output_path.write_bytes(rendered)

    def render_bytes(self, template_bytes: bytes, context: dict[str, Any]) -> bytes:
        """
        在内存中渲染并返回成品字节。

        失败时抛出 :class:`ValueError`（模板结构问题）或 :class:`RuntimeError`（表达式求值失败），
        由上层统一加上「第 N 行」前缀。
        """
        try:
            workbook = load_workbook(BytesIO(template_bytes), data_only=False, rich_text=False)
        except (BadZipFile, OSError, KeyError) as exc:
            msg = f"无法作为 xlsx 打开（需完整的 OOXML/ZIP）：{type(exc).__name__}: {exc}"
            raise ValueError(msg) from exc

        stats = ExcelRenderStats()
        try:
            for sheet in workbook.worksheets:
                self._render_sheet(sheet, context, stats)
            buffer = BytesIO()
            workbook.save(buffer)
            logger.debug(
                "Excel 渲染完成: 替换单元格={} 扩展区域={} 插入行={}",
                stats.replaced_cells,
                stats.expanded_regions,
                stats.inserted_rows,
            )
            return buffer.getvalue()
        finally:
            workbook.close()

    def _render_sheet(
        self,
        sheet: Worksheet,
        context: dict[str, Any],
        stats: ExcelRenderStats,
    ) -> None:
        """渲染一张工作表：先扩展区域，再填充表达式。"""
        regions = find_loop_regions(sheet)
        row_bindings: dict[int, tuple[str, Any]] = {}
        if regions:
            row_bindings = self._expand_regions(sheet, regions, context, stats)
        self._fill_expressions(sheet, context, stats, row_bindings)

    def _expand_regions(
        self,
        sheet: Worksheet,
        regions: list[LoopRegion],
        context: dict[str, Any],
        stats: ExcelRenderStats,
    ) -> dict[int, tuple[str, Any]]:
        """按上下文中的集合内容扩展每个区域，返回「成品行号 → 循环绑定」。"""
        plans: list[tuple[LoopRegion, list[Any]]] = []
        for region in regions:
            items = self._evaluate_iterable(region, context)
            if items is None:
                stats.skipped_expressions.append(
                    f"第 {region.marker_row} 行循环集合「{region.iterable_expression}」"
                    "无法求值，按空处理"
                )
                items = []
            plans.append((region, items))
        result = expand_regions(sheet, plans)
        stats.expanded_regions += result.expanded_regions
        stats.inserted_rows += result.inserted_rows
        stats.skipped_expressions.extend(result.notes)
        return result.row_items

    def _evaluate_iterable(self, region: LoopRegion, context: dict[str, Any]) -> list[Any] | None:
        """
        求出循环集合；缺失或不可迭代时返回 ``None``。

        这里必须拿到**原始对象**（列表），不能先用 ``{{ }}`` 渲染成文本，
        否则列表会被转成字符串而丢失结构。
        """
        try:
            value = self._jinja.compile_expression(region.iterable_expression)(**context)
        except Exception as exc:  # noqa: BLE001
            logger.debug(
                "循环集合求值失败: 行={} 表达式={!r} 错误={}",
                region.marker_row,
                region.iterable_expression,
                exc,
            )
            return None
        if isinstance(value, Undefined) or value is None:
            return None
        if isinstance(value, (str, bytes)):
            return None
        try:
            return list(value)
        except TypeError:
            return None

    def _fill_expressions(
        self,
        sheet: Worksheet,
        context: dict[str, Any],
        stats: ExcelRenderStats,
        row_bindings: dict[int, tuple[str, Any]],
    ) -> None:
        """把每个含 ``{{ … }}`` 的单元格替换成求值结果，并按格式还原类型。"""
        for expression in iter_cell_expressions(sheet):
            if not expression.has_expression:
                continue
            cell = sheet[expression.coordinate]
            if isinstance(cell, MergedCell):
                continue
            hint = CellTypeHint(
                data_type=cell.data_type,
                number_format=str(cell.number_format or "General"),
            )
            binding = row_bindings.get(expression.row)
            local_context = (
                {**context, binding[0]: binding[1]} if binding is not None else context
            )
            try:
                value = self._render_cell_text(
                    expression.text,
                    local_context,
                    hint,
                    cell.number_format,
                )
            except UndefinedError as exc:
                # 缺一列就整行失败，比产出半成品更安全；文案由上层加行号前缀。
                msg = f"单元格 {expression.coordinate} 的表达式无法求值（缺少数据列？）：{exc}"
                raise ValueError(msg) from exc
            except TemplateError as exc:
                msg = f"单元格 {expression.coordinate} 的表达式有语法错误：{exc}"
                raise ValueError(msg) from exc
            cell.value = value
            stats.replaced_cells += 1

    def _render_cell_text(
        self,
        text: str,
        context: dict[str, Any],
        hint: CellTypeHint,
        number_format: str,
    ) -> Any:
        """
        渲染单元格文本。

        - 整格只有一个表达式 → 直接写对应类型（数值/日期保持数值/日期，可参与公式）；
        - 含静态文本的混排（如 ``金额：{{ 金额 }}``）→ 只能是字符串，
          Excel 无法在一个单元格里混用类型与文本。
        """
        pure = _PURE_EXPRESSION_RE.match(text)
        if pure is not None:
            raw = self._evaluate_expression(pure.group(1), context)
            return self._coercer.coerce(
                self._stringify(raw),
                CellTypeHint(
                    data_type=self._infer_data_type(raw, hint),
                    number_format=number_format,
                ),
            )
        return self._render_template_text(text, context)

    def _evaluate_expression(self, expression: str, context: dict[str, Any]) -> Any:
        """
        求单个表达式的值，缺失变量时抛 :class:`~jinja2.exceptions.UndefinedError`。

        ``Environment.compile_expression`` 对缺失变量直接返回 ``None``（实测），
        无法区分「值为 None」与「变量不存在」，会静默写空。因此这里先用
        模板渲染以触发严格未定义报错，再单独求原值以保类型：

        1. ``{{ … }}`` 渲染 → 缺失变量时按 ``StrictUndefined`` 抛错；
        2. 渲染成功后再用 ``compile_expression`` 取原始对象（列表/数值/日期）。
        """
        self._jinja.from_string("{{ " + expression + " }}").render(**context)
        value = self._jinja.compile_expression(expression)(**context)
        return value

    def _render_template_text(self, text: str, context: dict[str, Any]) -> str:
        """把混排文本整段渲染成字符串。"""

        def replace(match: re.Match[str]) -> str:
            return self._stringify(self._evaluate_expression(match.group(1), context))

        return EXPRESSION_RE.sub(replace, text)

    @staticmethod
    def _stringify(value: Any) -> str:
        """把求值结果转成写回单元格的文本；``None`` 写成空串。"""
        if value is None:
            return ""
        if isinstance(value, bool):
            return "TRUE" if value else "FALSE"
        return str(value)

    @staticmethod
    def _infer_data_type(raw: Any, hint: CellTypeHint) -> str:
        """
        推断写回时应采用的 ``data_type``。

        求值结果本身是数值或日期时以它为准（比模板作者预设的格式更可靠）；
        否则沿用原单元格类型线索。
        """
        if isinstance(raw, bool):
            return "b"
        if isinstance(raw, (int, float)):
            return "n"
        from datetime import date, datetime

        if isinstance(raw, (datetime, date)):
            return "d"
        return hint.data_type


__all__ = ["ExcelRenderStats", "ExcelTemplateEngine"]
