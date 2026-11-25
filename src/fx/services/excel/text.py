"""单元格与列的显示文本转换：把 pandas 读出的标量统一成界面用字符串。"""

from __future__ import annotations

from typing import Any
import math
import pandas as pd


def excel_cell_text(value: Any) -> str:
    """表头单元格转为去空白字符串。空值与缺失都变成空串。"""
    if value is None:
        return ""
    if isinstance(value, float) and math.isnan(value):
        return ""
    try:
        if pd.isna(value):
            return ""
    except (TypeError, ValueError):
        pass
    return str(value).strip()


def cell_value_to_display_string(value: Any) -> str:
    """
    将单个标量转为展示字符串。整表加载请用 :func:`coerce_loaded_dataframe_to_strings`。

    公式缓存补写等少量单元格仍走这里；整列数据不逐格调用。
    """
    if value is None:
        return ""
    if isinstance(value, str):
        return value
    if isinstance(value, bool):
        return "TRUE" if value else "FALSE"
    if isinstance(value, float) and math.isnan(value):
        return ""
    try:
        if pd.isna(value):
            return ""
    except (TypeError, ValueError):
        pass
    return str(value)


def column_is_blank(series: pd.Series) -> bool:
    """整列是否没有可见文本。用向量运算，不逐格调用 Python。"""
    if series.empty:
        return True
    if pd.api.types.is_numeric_dtype(series) or pd.api.types.is_bool_dtype(series):
        return bool(series.isna().all())
    blank = series.isna() | series.astype("string").str.strip().eq("") | series.astype("string").isna()
    return bool(blank.all())


def _series_to_display_strings(series: pd.Series) -> pd.Series:
    """一列标量转为展示用 Python 字符串。空值与缺失都变成空串。"""
    if series.empty:
        return series.astype(object)
    if pd.api.types.is_bool_dtype(series):
        text = pd.Series("", index=series.index, dtype=object)
        text = text.mask(series.eq(True), "TRUE")
        text = text.mask(series.eq(False), "FALSE")
        return text.mask(series.isna(), "")
    if pd.api.types.is_numeric_dtype(series) or pd.api.types.is_datetime64_any_dtype(series):
        return series.astype("string").fillna("").astype(object)
    if pd.api.types.is_string_dtype(series) or _object_series_is_text(series):
        # ``read_excel(dtype=str)`` 已经是文本。只补空串，不再逐格 ``str()``。
        return series.fillna("")
    filled = series.where(series.notna(), "")
    return filled.astype(str).astype(object)


def _object_series_is_text(series: pd.Series) -> bool:
    """对象列的第一个有效值是否已经是字符串。空列视为文本。"""
    if series.dtype != object:
        return False
    for value in series:
        if value is None:
            continue
        if isinstance(value, float) and math.isnan(value):
            continue
        try:
            if pd.isna(value):
                continue
        except (TypeError, ValueError):
            pass
        return isinstance(value, str)
    return True


def coerce_loaded_dataframe_to_strings(df: pd.DataFrame) -> pd.DataFrame:
    """
    将整张表转为 ``object`` 列上的 Python ``str``，避免数字列与文本格冲突。

    按列做向量运算，不逐格调用 Python。表头列名规范为 ``str``，空单元格为 ``\"\"``。
    布尔列写成 ``TRUE`` / ``FALSE``。
    """
    names = [str(column) for column in df.columns]
    if df.empty:
        out = df.copy()
        out.columns = names
        return out
    # 按位置取列。合并标题会让多列同名，用列名取值会一次拿到好几列。
    body = pd.DataFrame(
        {
            index: _series_to_display_strings(df.iloc[:, index]).reset_index(drop=True)
            for index in range(df.shape[1])
        }
    )
    body.columns = names
    return body
