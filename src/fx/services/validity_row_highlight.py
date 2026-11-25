"""
根据「终止日期」类列与全局设置，计算数据表每行的有效期底色级别。

供 :class:`~fx.ui.models.dataframe_table_model.DataFrameTableModel` 在只读预览等场景使用。
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from datetime import date, datetime
from enum import Enum, auto
from typing import Any

import pandas as pd
from dateutil.parser import ParserError, parse as dateutil_parse

_CHINESE_YMD = re.compile(
    r"^\s*(\d{4})\s*年\s*(\d{1,2})\s*月\s*(\d{1,2})\s*日?\s*$",
)
_EMPTY_TOKENS = frozenset(
    {"", "nan", "none", "null", "-", "—", "--", "n/a", "na", "#n/a"},
)


class ValidityRowTier(Enum):
    """相对「今天」的到期紧迫程度（数值越大越紧迫）。"""

    NONE = auto()
    WARN = auto()
    URGENT = auto()
    EXPIRED = auto()


@dataclass(frozen=True)
class ValidityHighlightSettings:
    """与全局设置对话框一致的一组参数。"""

    enabled: bool
    column_substring: str
    urgent_within_days: int
    warn_within_days: int


def parse_cell_to_date(value: Any) -> date | None:
    """
    将单元格值解析为日历日期；无法解析时返回 ``None``。

    数据源多为字符串时，依次尝试：中文「年月日」、``pandas.to_datetime``、
    ``dateutil.parser``（先严格再宽松），并兼容 ``datetime`` / ``Timestamp`` /
    ``numpy`` 标量等。裸数字（``int`` / ``float``）当前不当作日期，避免与业务数值混淆。
    同列可混合格式，按单元格独立解析（不依赖首行）。
    """
    if value is None:
        return None
    try:
        if pd.isna(value):
            return None
    except (TypeError, ValueError):
        pass
    if isinstance(value, datetime):
        return value.date()
    if isinstance(value, date):
        return value
    if isinstance(value, pd.Timestamp):
        return value.to_pydatetime().date()
    # 暂不将 int/float（含 Excel 序列日）解析为日期，避免业务数字被误识别。
    # 恢复下方分支时请在文件顶部添加 ``import math``。
    # if isinstance(value, (int, float)) and not isinstance(value, bool):
    #     if isinstance(value, float) and (math.isnan(value) or math.isinf(value)):
    #         return None
    #     ts = pd.to_datetime(value, errors="coerce", unit="D", origin="1899-12-30")
    #     if not pd.isna(ts) and isinstance(ts, pd.Timestamp):
    #         return ts.to_pydatetime().date()
    #     ts2 = pd.to_datetime(value, errors="coerce")
    #     if not pd.isna(ts2) and isinstance(ts2, pd.Timestamp):
    #         return ts2.to_pydatetime().date()
    #     return None
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        return None
    if isinstance(value, str):
        return _parse_date_string(value)
    if hasattr(value, "item"):
        try:
            it = value.item()
        except Exception:
            it = None
        if it is not None and type(it) is not type(value):
            return parse_cell_to_date(it)
    ts = pd.to_datetime(value, errors="coerce")
    if pd.isna(ts):
        return None
    if isinstance(ts, pd.Timestamp):
        return ts.to_pydatetime().date()
    return None


def _parse_date_string(s: str) -> date | None:
    raw = s.strip()
    if not raw:
        return None
    if raw.lower() in _EMPTY_TOKENS:
        return None
    m = _CHINESE_YMD.match(raw)
    if m:
        y, mo, d = int(m.group(1)), int(m.group(2)), int(m.group(3))
        try:
            return date(y, mo, d)
        except ValueError:
            return None
    ts = pd.to_datetime(raw, errors="coerce")
    if not pd.isna(ts) and isinstance(ts, pd.Timestamp):
        return ts.to_pydatetime().date()
    try:
        dt = dateutil_parse(raw, yearfirst=True, fuzzy=False)
        return dt.date()
    except (ValueError, OverflowError, TypeError, ParserError):
        pass
    try:
        dt = dateutil_parse(raw, yearfirst=True, fuzzy=True)
        return dt.date()
    except (ValueError, OverflowError, TypeError, ParserError):
        return None


def classify_days_until_expiry(
    days_left: int | None,
    *,
    urgent_within_days: int,
    warn_within_days: int,
) -> ValidityRowTier:
    """
    根据「距离终止日期的整天数」分类。

    ``days_left`` 为 ``终止日 - 今天`` 的整天数：负数表示已过期；
    ``0`` 表示今天到期。
    """
    if days_left is None:
        return ValidityRowTier.NONE
    u = max(0, int(urgent_within_days))
    w = max(u, int(warn_within_days))
    if days_left < 0:
        return ValidityRowTier.EXPIRED
    if days_left <= u:
        return ValidityRowTier.URGENT
    if days_left <= w:
        return ValidityRowTier.WARN
    return ValidityRowTier.NONE


def termination_column_indices(column_names: list[str], substring: str) -> list[int]:
    """列名包含 ``substring`` 的列下标（从左到右）。``substring`` 为空时返回空列表。"""
    sub = (substring or "").strip()
    if not sub:
        return []
    out: list[int] = []
    for i, name in enumerate(column_names):
        if sub in str(name):
            out.append(i)
    return out


def row_termination_date(
    df: pd.DataFrame,
    row_index: int,
    col_indices: list[int],
) -> date | None:
    """取该行在指定列中第一个能解析为日期的值。"""
    for ci in col_indices:
        if ci >= len(df.columns):
            continue
        val = df.iat[row_index, ci]
        d = parse_cell_to_date(val)
        if d is not None:
            return d
    return None


def compute_row_validity_tiers(
    df: pd.DataFrame,
    settings: ValidityHighlightSettings,
    today: date | None = None,
) -> list[ValidityRowTier]:
    """
    为 ``df`` 每一行计算 :class:`ValidityRowTier`。

    若未启用或找不到匹配列名，则全部为 ``NONE``。
    """
    n = len(df)
    if n == 0 or not settings.enabled:
        return [ValidityRowTier.NONE] * n
    cols = termination_column_indices(list(df.columns), settings.column_substring)
    if not cols:
        return [ValidityRowTier.NONE] * n
    tday = today or date.today()
    tiers: list[ValidityRowTier] = []
    for r in range(n):
        end = row_termination_date(df, r, cols)
        if end is None:
            tiers.append(ValidityRowTier.NONE)
            continue
        days_left = (end - tday).days
        tiers.append(
            classify_days_until_expiry(
                days_left,
                urgent_within_days=settings.urgent_within_days,
                warn_within_days=settings.warn_within_days,
            ),
        )
    return tiers


__all__ = [
    "ValidityHighlightSettings",
    "ValidityRowTier",
    "classify_days_until_expiry",
    "compute_row_validity_tiers",
    "parse_cell_to_date",
    "row_termination_date",
    "termination_column_indices",
]
