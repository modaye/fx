"""单元格表达式的扫描与变量提取。

Excel 模板里的占位符就是单元格文本中的 Jinja 表达式（与 Word 模板同一套语法）：

- ``{{ 列名 }}``：把数据表该列的值写入单元格；
- ``项目：{{ 名称 }}``：与静态文本混排；
- ``{% for x in 列 %}` … `{% endfor %}``：区域扩展（由 :mod:`.regions` 处理）。

本模块只负责「扫出哪些单元格含表达式」与「模板引用了哪些变量」，
不认识区域语义，也不改单元格。
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import TYPE_CHECKING

from jinja2 import Environment, TemplateSyntaxError
from jinja2.meta import find_undeclared_variables
from loguru import logger

if TYPE_CHECKING:  # pragma: no cover - 仅用于类型标注
    from openpyxl.worksheet.worksheet import Worksheet

# 混排单元格里可能同时有静态文本与多个表达式，逐个替换。
EXPRESSION_RE = re.compile(r"\{\{(.*?)\}\}", re.DOTALL)
# 语句块（for / if / endfor …）。区域扩展依赖它，单值渲染时会被清掉。
STATEMENT_RE = re.compile(r"\{%.*?%\}", re.DOTALL)
# 任何 Jinja 标记，用于快速判断单元格是否「值得处理」。
ANY_TAG_RE = re.compile(r"\{\{|\{%")


@dataclass(frozen=True, slots=True)
class CellExpression:
    """一个含 Jinja 标记的单元格。"""

    coordinate: str
    """``A1`` 形式的坐标。"""

    row: int
    """行号（1 基）。"""

    column: int
    """列号（1 基）。"""

    text: str
    """单元格原始文本。"""

    @property
    def is_block_marker(self) -> bool:
        """单元格是否只包含语句块（``{% for %}`` 等），即区域边界标记。"""
        stripped = STATEMENT_RE.sub("", self.text).strip()
        return not stripped

    @property
    def has_expression(self) -> bool:
        """单元格是否含取值表达式（``{{ … }}``）。"""
        return bool(EXPRESSION_RE.search(self.text))


def iter_cell_expressions(sheet: Worksheet) -> list[CellExpression]:
    """扫出工作表内所有含 Jinja 标记的单元格，按行、列顺序返回。"""
    found: list[CellExpression] = []
    for row in sheet.iter_rows():
        for cell in row:
            value = cell.value
            if not isinstance(value, str) or not ANY_TAG_RE.search(value):
                continue
            found.append(
                CellExpression(
                    coordinate=cell.coordinate,
                    row=cell.row,
                    column=cell.column,
                    text=value,
                )
            )
    return found


def strip_statement_blocks(text: str) -> str:
    """去掉语句块，只留取值表达式所在的文本（用于纯单值渲染场景）。"""
    return STATEMENT_RE.sub("", text)


# 语句块正则：拼接变量源时用于判断循环是否已闭合。
_FOR_BLOCK_RE = re.compile(r"\{%-?\s*for\s+.+?\s*-?%\}", re.DOTALL)
_ENDFOR_BLOCK_RE = re.compile(r"\{%-?\s*endfor\s*-?%\}", re.DOTALL)


def build_variable_source(template_paths: list[tuple[str, str]]) -> str:
    """
    把一张工作表内所有单元格文本拼成可解析的 Jinja 源。

    语句块与表达式原样保留（否则 ``for`` 循环里的变量名会丢失上下文）。
    循环标记在 Excel 里可能分布在不同单元格、且不保证成对出现完整上下文
    （例如只扫到含表达式的单元格），因此拼接后若 ``for`` 未闭合就自动补齐
    ``endfor``，避免整份模板因缺闭合而无法提取变量。

    :param template_paths: ``[(单元格坐标, 文本), …]``
    """
    parts: list[str] = []
    open_loops = 0
    for _coordinate, text in template_paths:
        cleaned = _PROPRIETARY_TAG_RE.sub("", text)
        if not cleaned.strip():
            continue
        parts.append(cleaned)
        open_loops += len(_FOR_BLOCK_RE.findall(cleaned)) - len(_ENDFOR_BLOCK_RE.findall(cleaned))
    parts.extend(["{% endfor %}"] * max(open_loops, 0))
    return "\n".join(parts)


# xltpl 专有标签（``{% img %}`` 等）。本项目的 Excel 模板不使用它们，
# 但用户模板可能从别处继承了这些写法，解析变量时忽略而不报错。
_PROPRIETARY_TAG_RE = re.compile(
    r"\{%-?\s*(?:img|xv|cell|row|node|noop|yn|xyn|op)\b.*?-?%\}",
    re.DOTALL,
)


def extract_jinja_variables(source: str) -> set[str]:
    """
    从拼接好的 Jinja 源中提取未声明变量名。

    语法错误时**不抛异常**，只记日志并返回空集合：模板本身的问题应由渲染阶段
    给出更精确的报错（含具体单元格），校验阶段不应因一条坏表达式整体失败。
    """
    if not source.strip():
        return set()
    try:
        parsed = Environment().parse(source)
    except TemplateSyntaxError as exc:
        logger.warning("Excel 模板表达式解析失败，跳过变量提取: {}", exc)
        return set()
    return set(find_undeclared_variables(parsed))


__all__ = [
    "ANY_TAG_RE",
    "EXPRESSION_RE",
    "STATEMENT_RE",
    "CellExpression",
    "build_variable_source",
    "extract_jinja_variables",
    "iter_cell_expressions",
    "strip_statement_blocks",
]
