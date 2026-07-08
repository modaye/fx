"""Excel 合并标题行检测与表头行选择。"""

from __future__ import annotations

from io import BytesIO

import openpyxl

from fx.services.spreadsheet_service import (
    SpreadsheetService,
    detect_excel_header_layout,
    detect_excel_header_row_0based,
)


def _workbook_bytes_with_title_row() -> bytes:
    wb = openpyxl.Workbook()
    ws = wb.active
    ws.title = "Sheet1"
    ws.merge_cells("A1:C1")
    ws["A1"] = "2024 年度报表"
    ws["A2"] = "名称"
    ws["B2"] = "数量"
    ws["C2"] = "备注"
    ws["A3"] = "苹果"
    ws["B3"] = "10"
    ws["C3"] = "红"
    bio = BytesIO()
    wb.save(bio)
    return bio.getvalue()


def _workbook_bytes_with_two_title_rows() -> bytes:
    wb = openpyxl.Workbook()
    ws = wb.active
    ws.title = "Sheet1"
    ws.merge_cells("A1:C1")
    ws["A1"] = "2024 年度报表"
    ws.merge_cells("A2:C2")
    ws["A2"] = "第一季度"
    ws["A3"] = "名称"
    ws["B3"] = "数量"
    ws["C3"] = "备注"
    ws["A4"] = "苹果"
    ws["B4"] = "10"
    ws["C4"] = "红"
    bio = BytesIO()
    wb.save(bio)
    return bio.getvalue()


def _workbook_bytes_simple_header() -> bytes:
    wb = openpyxl.Workbook()
    ws = wb.active
    ws.title = "Data"
    ws["A1"] = "名称"
    ws["B1"] = "数量"
    ws["A2"] = "梨"
    ws["B2"] = "3"
    bio = BytesIO()
    wb.save(bio)
    return bio.getvalue()


def test_detect_merged_title_row_uses_second_row_as_header() -> None:
    data = _workbook_bytes_with_title_row()
    layout = detect_excel_header_layout(data, "Sheet1")
    assert layout.header_rows_0based == (0, 1)
    assert detect_excel_header_row_0based(data, "Sheet1") == 1
    assert layout.first_data_row_1based == 3


def test_detect_two_merged_title_rows() -> None:
    data = _workbook_bytes_with_two_title_rows()
    layout = detect_excel_header_layout(data, "Sheet1")
    assert layout.header_rows_0based == (0, 1, 2)
    assert layout.first_data_row_1based == 4
    assert layout.flat_column_names[0] == "2024 年度报表 / 第一季度 / 名称"


def test_detect_simple_header_stays_on_first_row() -> None:
    data = _workbook_bytes_simple_header()
    layout = detect_excel_header_layout(data, "Data")
    assert layout.header_rows_0based == (0,)
    assert detect_excel_header_row_0based(data, "Data") == 0


def test_load_sheet_from_bytes_reads_merged_title_workbook() -> None:
    data = _workbook_bytes_with_title_row()
    ss = SpreadsheetService()
    df = ss.load_sheet_from_bytes(data, name="book.xlsx", sheet_name="Sheet1")
    assert list(df.columns) == ["2024 年度报表 / 名称", "2024 年度报表 / 数量", "2024 年度报表 / 备注"]
    assert df.iloc[0]["2024 年度报表 / 名称"] == "苹果"


def _workbook_bytes_title_header_data_with_merged_data_row() -> bytes:
    """标题 + 列名 + 首行数据区含横向合并（不应再多吃一行表头）。"""
    wb = openpyxl.Workbook()
    ws = wb.active
    ws.title = "Sheet1"
    ws.merge_cells("A1:C1")
    ws["A1"] = "报表"
    ws["A2"] = "名称"
    ws["B2"] = "数量"
    ws["C2"] = "备注"
    ws.merge_cells("A3:B3")
    ws["A3"] = "苹果"
    ws["C3"] = "红"
    bio = BytesIO()
    wb.save(bio)
    return bio.getvalue()


def test_data_row_horizontal_merge_does_not_extend_header() -> None:
    data = _workbook_bytes_title_header_data_with_merged_data_row()
    layout = detect_excel_header_layout(data, "Sheet1")
    assert layout.header_rows_0based == (0, 1)
    assert layout.first_data_row_1based == 3
    ss = SpreadsheetService()
    df = ss.load_sheet_from_bytes(data, name="book.xlsx", sheet_name="Sheet1")
    assert df.iloc[0][df.columns[0]] == "苹果"


def _workbook_bytes_title_and_grouped_column_header_row() -> bytes:
    """第 1 行大标题 + 第 2 行分组合并列名（多列不同文案）→ 仅 2 行表头。"""
    wb = openpyxl.Workbook()
    ws = wb.active
    ws.title = "Sheet1"
    ws.merge_cells("A1:E1")
    ws["A1"] = "月度报表"
    ws.merge_cells("A2:B2")
    ws["A2"] = "名称"
    ws.merge_cells("C2:D2")
    ws["C2"] = "数量"
    ws["E2"] = "备注"
    ws["A3"] = "苹果"
    ws["B3"] = "红"
    ws["C3"] = "10"
    ws["D3"] = "箱"
    ws["E3"] = "ok"
    bio = BytesIO()
    wb.save(bio)
    return bio.getvalue()


def _workbook_bytes_title_sparse_header_dense_first_data() -> bytes:
    """列名行非空列少于首行数据时，仍只应识别 2 行表头。"""
    wb = openpyxl.Workbook()
    ws = wb.active
    ws.title = "Sheet1"
    ws.merge_cells("A1:E1")
    ws["A1"] = "报表"
    ws["A2"] = "名称"
    ws["B2"] = "数量"
    ws["A3"] = "a"
    ws["B3"] = "1"
    ws["C3"] = "x"
    ws["D3"] = "y"
    ws["E3"] = "z"
    bio = BytesIO()
    wb.save(bio)
    return bio.getvalue()


def test_grouped_column_header_row_is_not_third_header_line() -> None:
    data = _workbook_bytes_title_and_grouped_column_header_row()
    layout = detect_excel_header_layout(data, "Sheet1")
    assert layout.header_rows_0based == (0, 1)
    assert layout.first_data_row_1based == 3


def test_dense_first_data_does_not_extend_header() -> None:
    data = _workbook_bytes_title_sparse_header_dense_first_data()
    layout = detect_excel_header_layout(data, "Sheet1")
    assert layout.header_rows_0based == (0, 1)
    assert layout.first_data_row_1based == 3
    ss = SpreadsheetService()
    df = ss.load_sheet_from_bytes(data, name="book.xlsx", sheet_name="Sheet1")
    assert df.iloc[0][df.columns[0]] == "a"


def _workbook_bytes_title_with_corner_label() -> bytes:
    """第 1 行大标题合并 + 角标单元格（多文案）→ 仍应识别 2 行表头。"""
    wb = openpyxl.Workbook()
    ws = wb.active
    ws.title = "Sheet1"
    ws.merge_cells("A1:C1")
    ws["A1"] = "月度报表"
    ws["D1"] = "单位：万元"
    ws["A2"] = "名称"
    ws["B2"] = "数量"
    ws["C2"] = "备注"
    ws["A3"] = "苹果"
    bio = BytesIO()
    wb.save(bio)
    return bio.getvalue()


def test_title_row_with_corner_label_still_detects_merge_header() -> None:
    data = _workbook_bytes_title_with_corner_label()
    layout = detect_excel_header_layout(data, "Sheet1")
    assert layout.header_rows_0based == (0, 1)
    assert "月度报表" in layout.flat_column_names[0]
    ss = SpreadsheetService()
    df = ss.load_sheet_from_bytes(data, name="book.xlsx", sheet_name="Sheet1")
    assert df.iloc[0][df.columns[0]] == "苹果"


def test_load_sheet_from_bytes_reads_two_title_rows() -> None:
    data = _workbook_bytes_with_two_title_rows()
    ss = SpreadsheetService()
    df = ss.load_sheet_from_bytes(data, name="book.xlsx", sheet_name="Sheet1")
    assert "第一季度" in df.columns[0]
    assert "名称" in df.columns[0]
    assert df.iloc[0][df.columns[0]] == "苹果"
