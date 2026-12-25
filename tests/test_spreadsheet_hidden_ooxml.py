"""OOXML zip 快速路径与 openpyxl 隐藏列结果对齐的回归测试。"""

from __future__ import annotations

from io import BytesIO

import pytest
from openpyxl import Workbook

from fx.core.document.excel.hidden_columns import (
    drop_hidden_excel_columns_bytes,
    excel_hidden_column_0based_indexes_bytes,
    excel_hidden_column_0based_indexes_workbook,
)
from fx.core.document.excel.service import SpreadsheetService


def _workbook_bytes_with_hidden_column_b() -> bytes:
    wb = Workbook()
    ws = wb.active
    assert ws is not None
    ws["A1"] = "a"
    ws["B1"] = "b"
    ws.column_dimensions["B"].hidden = True
    buf = BytesIO()
    wb.save(buf)
    return buf.getvalue()


def test_ooxml_zip_matches_openpyxl_hidden_columns() -> None:
    """轻量 zip 解析得到的隐藏列集合应与全量 openpyxl 合并逻辑一致。"""
    data = _workbook_bytes_with_hidden_column_b()

    from openpyxl import load_workbook

    wb = load_workbook(BytesIO(data), read_only=False, data_only=True)
    try:
        expected = excel_hidden_column_0based_indexes_workbook(wb, 0)
    finally:
        wb.close()

    fast = excel_hidden_column_0based_indexes_bytes(data, 0)
    assert fast == expected
    assert 1 in fast


@pytest.mark.parametrize("sheet_arg", [0, "Sheet"])
def test_hidden_columns_by_index_or_name(sheet_arg: int | str) -> None:
    data = _workbook_bytes_with_hidden_column_b()
    idx = excel_hidden_column_0based_indexes_bytes(data, sheet_arg)
    assert 1 in idx


def test_preview_load_retains_excel_hidden_columns_for_batch_generate() -> None:
    """预览加载不再剔除 Excel 隐藏列，批量 Word 生成可使用完整列集。"""
    data = _workbook_bytes_with_hidden_column_b()
    ss = SpreadsheetService()
    df = ss.load_sheet_from_bytes(data, name="t.xlsx", sheet_name=0, file_format_hint=".xlsx")
    assert len(df.columns) >= 2
    dropped = drop_hidden_excel_columns_bytes(df, data, 0)
    assert len(dropped.columns) < len(df.columns)
