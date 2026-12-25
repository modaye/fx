"""以文本方式读取工作表：优先 calamine，声明了 ``dimension`` 的截行读取改用 openpyxl。"""

from __future__ import annotations

from io import BytesIO
from loguru import logger
from typing import Any
import pandas as pd

from fx.core.document.excel.header import (
    ExcelHeaderLayout,
    cached_header_layout,
    detect_excel_header_layout,
    header_layout_cache_key,
    header_span_from_zero_based_merges,
    layout_from_string_frame,
    remember_header_layout,
)
from fx.core.document.excel.ooxml import (
    ooxml_merged_ranges_0based,
    worksheet_declared_row_count,
    worksheet_declares_dimension_before_sheet_data,
)
from fx.core.document.excel.text import column_is_blank


# 预览先交给界面的数据行数。QTableView 只绘制可见行，这一屏足够先滚动。
EXCEL_PREVIEW_DATA_ROWS = 200

#: 截行读取至少能省掉这么多行时，才值得换用能提前停的引擎。
#: 表短于这个余量时，多扫一遍比换引擎更划算。
_EXCEL_TRIM_WORTHY_ROWS = 800


def _excel_string_read_engines(data: bytes, sheet_name: str | int, nrows: int | None) -> tuple[str, str]:
    """
    先试的引擎在前。

    只有"截行确实能省下大量解析"时才用 openpyxl：工作表声明了 ``dimension``，
    且总行数比要读的行多出足够多。宽而短的计算表整表也只有十几行，
    换引擎省不下解析，反而多付一次整表打开的开销。
    """
    if nrows is None or not worksheet_declares_dimension_before_sheet_data(data, sheet_name):
        return ("calamine", "openpyxl")
    declared = worksheet_declared_row_count(data, sheet_name)
    if declared is None or declared - nrows < _EXCEL_TRIM_WORTHY_ROWS:
        return ("calamine", "openpyxl")
    return ("openpyxl", "calamine")


def _read_excel_strings(
    data: bytes,
    sheet_name: str | int,
    *,
    skiprows: int = 0,
    nrows: int | None = None,
) -> pd.DataFrame:
    """
    按文本读入工作表。

    只取前若干行、且工作表在 ``sheetData`` 之前声明了 ``dimension`` 时用 openpyxl，读到 ``nrows`` 即停。
    整表读取，以及没有该标记的工作表，用 calamine。所选引擎失败时换另一个，仍然 ``dtype=str``。
    """
    common: dict[str, Any] = {"sheet_name": sheet_name, "dtype": str, "header": None}
    if skiprows:
        common["skiprows"] = skiprows
    if nrows is not None:
        common["nrows"] = nrows
    engines = _excel_string_read_engines(data, sheet_name, nrows)
    last_error: Exception | None = None
    for index, engine in enumerate(engines):
        try:
            frame = pd.read_excel(BytesIO(data), engine=engine, **common)
        except Exception as exc:  # noqa: BLE001
            last_error = exc
            if index + 1 < len(engines):
                logger.debug("Excel {} 读取失败，改用 {}: {}", engine, engines[index + 1], exc)
                continue
            raise
        if not isinstance(frame, pd.DataFrame):
            msg = "无法将工作表读为二维表"
            raise ValueError(msg)
        return frame
    if last_error is not None:
        raise last_error
    msg = "无法将工作表读为二维表"
    raise ValueError(msg)


def _assign_excel_column_names(df: pd.DataFrame, layout: ExcelHeaderLayout) -> pd.DataFrame:
    """套用展平列名，并去掉尾部全空的 Unnamed 列。"""
    if layout.flat_column_names:
        names = list(layout.flat_column_names)
        if len(names) < len(df.columns):
            names.extend(f"列{i + 1}" for i in range(len(names), len(df.columns)))
        df.columns = names[: len(df.columns)]
    else:
        df.columns = [str(column) for column in df.columns]
    drop_cols = [
        column
        for column in df.columns
        if str(column).startswith("Unnamed:") and column_is_blank(df[column])
    ]
    if drop_cols:
        df = df.drop(columns=drop_cols)
    return df


def _body_from_raw_strings(
    raw: pd.DataFrame,
    layout: ExcelHeaderLayout,
    max_data_rows: int | None,
) -> pd.DataFrame:
    """去掉表头行，并在预览时只保留前若干数据行。"""
    skip = len(layout.header_rows_0based)
    if skip >= len(raw):
        body = raw.iloc[0:0].copy()
    else:
        body = raw.iloc[skip:].reset_index(drop=True)
    if max_data_rows is not None and len(body) > max_data_rows:
        body = body.iloc[:max_data_rows].reset_index(drop=True)
    return _assign_excel_column_names(body, layout)


def _read_body_with_layout(
    data: bytes,
    sheet_name: str,
    layout: ExcelHeaderLayout,
    max_data_rows: int | None,
) -> pd.DataFrame:
    """按表头布局跳过标题行，并套用展平后的列名。"""
    frame = _read_excel_strings(
        data,
        sheet_name,
        skiprows=len(layout.header_rows_0based),
        nrows=max_data_rows,
    )
    return _assign_excel_column_names(frame, layout)


def load_excel_sheet_for_display(
    data: bytes,
    sheet_name: str,
    *,
    max_data_rows: int | None = None,
) -> pd.DataFrame:
    """
    按文本读取一张工作表。

    表头来自同一次 ``read_excel(dtype=str)`` 的前几行，加上 OOXML 合并区。
    ``max_data_rows`` 有值时只解析表头加这些数据行，供界面先显示。
    这次截行读取在"工作表声明了 ``dimension`` 且行数明显多于要读的行"时改用 openpyxl，
    以便读到行数上限就停止；宽而短的表仍走 calamine。
    """
    cache_key = header_layout_cache_key(data, sheet_name)
    cached = cached_header_layout(cache_key)
    if cached is not None:
        return _read_body_with_layout(data, sheet_name, cached, max_data_rows)

    merges = ooxml_merged_ranges_0based(data, sheet_name)
    if merges is None:
        # zip 部件解析不出来：改走 calamine/openpyxl 的表头识别，由它自己缓存布局。
        return _read_body_with_layout(
            data, sheet_name, detect_excel_header_layout(data, sheet_name), max_data_rows
        )

    header_end, _span_count = header_span_from_zero_based_merges(merges, limit_rows=15)
    raw_nrows = None if max_data_rows is None else header_end + 1 + max_data_rows
    raw = _read_excel_strings(data, sheet_name, nrows=raw_nrows)
    layout = layout_from_string_frame(raw, merges, sheet_name)
    remember_header_layout(cache_key, layout)
    return _body_from_raw_strings(raw, layout, max_data_rows)
