"""按模板格式拆分数据行：Word 行与 Excel 行各自成批生成。

同一份数据表的「模板文件」列可能只含一种格式，也可能 Word 与 Excel 混排。
工具栏上「生成 … Word 文档」与「生成 … Excel 文档」两个按钮因此各自只处理
自己那部分行；本模块只做后缀归类，不访问工作区（模板是否存在由渲染阶段判断）。
"""

from __future__ import annotations

import pandas as pd

from fx.domain.template_generation import template_cell_suffix
from fx.services.template_engine.base import TemplateFormat


def template_suffix_series(df: pd.DataFrame, template_column: str) -> pd.Series:
    """
    返回与 ``df`` 行对齐的模板后缀序列（小写含点号，无法识别处为 ``None``）。

    列不存在时返回全空的同长度序列，调用方无需再判列。
    """
    if template_column not in df.columns:
        return pd.Series([None] * len(df), index=df.index, dtype="object")
    return df[template_column].map(template_cell_suffix)


def rows_for_template_format(
    df: pd.DataFrame,
    row_indices: list[int],
    template_column: str,
    template_format: TemplateFormat,
) -> list[int]:
    """从 ``row_indices`` 中挑出模板后缀属于 ``template_format`` 的行（保持原顺序）。"""
    suffixes = template_suffix_series(df, template_column)
    wanted = template_format.suffix
    total = len(suffixes)
    picked: list[int] = []
    for row_index in row_indices:
        if 0 <= row_index < total and suffixes.iat[row_index] == wanted:
            picked.append(row_index)
    return picked


__all__ = [
    "rows_for_template_format",
    "template_suffix_series",
]
