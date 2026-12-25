"""单元格值还原：把数据表中的文本按目标单元格的格式写回正确类型。

数据表经 :func:`~fx.core.document.excel.text.coerce_loaded_dataframe_to_strings` 后**全是字符串**。
直接写进 Excel 会让金额变成文本（无法求和）、日期变成字符串（无法按日期排序），
所以写回前必须按目标单元格的期望类型还原。

还原策略分两级，优先使用信息更可靠的一级：

1. **原始单元格类型**：模板里该占位符所在单元格原本是数字/日期/布尔，说明作者期望的就是该类型；
2. **数字格式推断**：占位符本身必然是文本，退化看所在单元格的 ``number_format``
   （``#,##0.00`` → 数字，``yyyy-mm-dd`` → 日期，``0.00%`` → 百分比）。

两级都不匹配时**保持字符串**。这一步宁可保守：把编号 ``007`` 误转成数字 ``7``
造成的损失，远大于把数字留成文本。
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from datetime import date, datetime
from typing import Any

from loguru import logger

# openpyxl 单元格 data_type：'n' 数字 / 's' 共享字符串 / 'str' 公式字符串 / 'b' 布尔 / 'd' 日期 / 'e' 错误
_NUMERIC_TYPES = frozenset({"n", "f"})
_DATE_TYPES = frozenset({"d"})

# 常见日期书写格式，按优先级尝试；都失败则保持字符串。
_DATE_PATTERNS: tuple[str, ...] = (
    "%Y-%m-%d",
    "%Y/%m/%d",
    "%Y.%m.%d",
    "%Y年%m月%d日",
    "%Y-%m-%d %H:%M:%S",
    "%Y/%m/%d %H:%M:%S",
    "%Y-%m-%d %H:%M",
    "%Y/%m/%d %H:%M",
)

# 数字格式中出现这些片段即视为日期/时间格式。
_DATE_FORMAT_TOKENS: tuple[str, ...] = ("yy", "yyyy", "dd", "m/d", "h:", "hh", "ss")
# 数字格式中出现这些片段即视为数值格式（含千分位、小数、科学计数）。
_NUMBER_FORMAT_TOKENS: tuple[str, ...] = ("0", "#", "?", "e+", "e-")

_INT_RE = re.compile(r"^[+-]?\d+$")
_FLOAT_RE = re.compile(r"^[+-]?(?:\d+\.?\d*|\.\d+)(?:[eE][+-]?\d+)?$")
_THOUSANDS_RE = re.compile(r"^[+-]?\d{1,3}(?:,\d{3})+(?:\.\d+)?$")
_TRUE_TEXT = frozenset({"true", "是", "yes", "y"})
_FALSE_TEXT = frozenset({"false", "否", "no", "n"})
_EMPTY_TEXT = frozenset({"", "none", "null", "nan", "-", "—"})


@dataclass(frozen=True, slots=True)
class CellTypeHint:
    """目标单元格的类型线索，用于把文本还原成合适的 Python 值。"""

    data_type: str = "s"
    """原单元格的 openpyxl ``data_type``；占位符通常是 ``'s'``。"""

    number_format: str = "General"
    """原单元格的数字格式字符串。"""

    @property
    def is_date_format(self) -> bool:
        """数字格式是否表达日期/时间。"""
        return self._format_has(_DATE_FORMAT_TOKENS)

    @property
    def is_number_format(self) -> bool:
        """数字格式是否表达数值（含千分位、百分比、科学计数）。"""
        fmt = self.number_format.lower()
        if fmt in ("general", "@", ""):
            return False
        return self._format_has(_NUMBER_FORMAT_TOKENS)

    @property
    def is_percent_format(self) -> bool:
        """数字格式是否表达百分比。"""
        return "%" in self.number_format

    @property
    def is_text_format(self) -> bool:
        """数字格式是否显式声明为文本（``@``）。"""
        return self.number_format.strip() == "@"

    def _format_has(self, tokens: tuple[str, ...]) -> bool:
        fmt = self.number_format.lower()
        if fmt in ("general", ""):
            return False
        return any(token in fmt for token in tokens)


class CellValueCoercer:
    """
    把数据表文本还原成目标单元格应有的 Python 值。

    无状态、可复用；判定顺序依次为：空值 → 显式文本格式 → 日期 → 布尔 → 数字 → 字符串。
    """

    def coerce(self, raw: Any, hint: CellTypeHint) -> Any:
        """返回应写入单元格的值；无法安全推断时原样返回文本。"""
        if raw is None:
            return None
        if not isinstance(raw, str):
            # 数据表若已是数值/日期类型（例如调用方绕过了字符串化），直接沿用。
            return raw

        text = raw.strip()
        if text.lower() in _EMPTY_TEXT:
            return None
        if hint.is_text_format:
            # 模板作者明确要求文本，尊重原样（保留编号前导零等）。
            return raw

        if hint.is_date_format or hint.data_type in _DATE_TYPES:
            parsed = self._parse_date(text)
            if parsed is not None:
                return parsed
            # 日期格式但解析不出日期时保持文本，避免写入错误的时间值。
            return raw

        if hint.data_type == "b":
            parsed_bool = self._parse_bool(text)
            if parsed_bool is not None:
                return parsed_bool
            return raw

        if hint.is_percent_format:
            return self._parse_percent(text, raw)

        if hint.is_number_format or hint.data_type in _NUMERIC_TYPES:
            return self._parse_number(text, raw)

        return raw

    @staticmethod
    def _parse_date(text: str) -> datetime | None:
        """按常见格式解析日期时间；全部失败返回 ``None``。"""
        for pattern in _DATE_PATTERNS:
            try:
                return datetime.strptime(text, pattern)
            except ValueError:
                continue
        iso_candidate = text.replace("/", "-")
        try:
            return datetime.fromisoformat(iso_candidate)
        except ValueError:
            return None

    @staticmethod
    def _parse_bool(text: str) -> bool | None:
        lowered = text.lower()
        if lowered in _TRUE_TEXT:
            return True
        if lowered in _FALSE_TEXT:
            return False
        return None

    @staticmethod
    def _parse_number(text: str, fallback: Any) -> Any:
        """解析数字；带千分位的先去掉逗号。解析失败返回原文本。"""
        candidate = text
        if _THOUSANDS_RE.match(candidate):
            candidate = candidate.replace(",", "")
        if _INT_RE.match(candidate):
            try:
                return int(candidate)
            except ValueError:
                return fallback
        if _FLOAT_RE.match(candidate):
            try:
                return float(candidate)
            except ValueError:
                return fallback
        return fallback

    def _parse_percent(self, text: str, fallback: Any) -> Any:
        """
        解析百分比。

        Excel 内部以小数存储百分比（``50%`` 存为 ``0.5``）。数据表里可能是 ``"50%"``
        或 ``"0.5"`` 两种写法，按是否带百分号区分，避免数值被缩小 100 倍。
        """
        if text.endswith("%"):
            body = text[:-1].strip()
            parsed = self._parse_number(body, None)
            if isinstance(parsed, (int, float)):
                return parsed / 100.0
            logger.debug("百分比单元格无法解析，保留原文本: {!r}", text)
            return fallback
        return self._parse_number(text, fallback)


def parse_cell_reference(ref: str) -> tuple[int, int] | None:
    """
    把 ``A1`` 形式的单元格引用解析为 ``(行号 1 基, 列号 1 基)``。

    引用含 ``$`` 或跨表标记时返回 ``None``（本渲染器不支持这类写法）。
    """
    text = ref.strip().replace("$", "")
    if not text or "!" in text or ":" in text:
        return None
    letters = ""
    digits = ""
    for char in text:
        if char.isalpha():
            if digits:
                return None
            letters += char
        elif char.isdigit():
            digits += char
        else:
            return None
    if not letters or not digits:
        return None
    column = 0
    for char in letters.upper():
        column = column * 26 + (ord(char) - ord("A") + 1)
    try:
        row = int(digits)
    except ValueError:
        return None
    if row < 1 or column < 1:
        return None
    return row, column


__all__ = [
    "CellTypeHint",
    "CellValueCoercer",
    "parse_cell_reference",
]
