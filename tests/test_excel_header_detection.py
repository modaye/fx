"""Excel 合并标题行检测与表头行选择。"""

from __future__ import annotations

from io import BytesIO

import openpyxl

from fx.core.document.excel.header import (
    clear_excel_header_layout_cache,
    detect_excel_header_layout,
    detect_excel_header_row_0based,
)
from fx.core.document.excel.service import SpreadsheetService


def _workbook_bytes_with_vertical_title_block() -> bytes:
    """自第 1 行起的纵向合并标题（占 2 行）+ 第 3 行列名。"""
    wb = openpyxl.Workbook()
    ws = wb.active
    ws.title = "Sheet1"
    ws.merge_cells("A1:C2")
    ws["A1"] = "2024 年度报表"
    ws["A3"] = "名称"
    ws["B3"] = "数量"
    ws["C3"] = "备注"
    ws["A4"] = "苹果"
    ws["B4"] = "10"
    ws["C4"] = "红"
    bio = BytesIO()
    wb.save(bio)
    return bio.getvalue()


def _workbook_bytes_with_second_vertical_block_not_from_row_one() -> bytes:
    """第 3 行起的纵向合并不参与跨行，仅第 1 段自第 1 行的纵向标题延伸。"""
    wb = openpyxl.Workbook()
    ws = wb.active
    ws.title = "Sheet1"
    ws.merge_cells("A1:C2")
    ws["A1"] = "2024 年度报表"
    ws.merge_cells("A3:C4")
    ws["A3"] = "第一季度"
    ws["A5"] = "名称"
    ws["B5"] = "数量"
    ws["C5"] = "备注"
    ws["A6"] = "苹果"
    bio = BytesIO()
    wb.save(bio)
    return bio.getvalue()


def _workbook_bytes_horizontal_title_only() -> bytes:
    """仅横向合并标题、无纵向合并 → 单行表头。"""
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


def _workbook_bytes_two_level_header_with_rowspan() -> bytes:
    """两行列表头：部分列纵向合并跨两行，分组列在第 2 行有子表头；第 3 行是数据。"""
    wb = openpyxl.Workbook()
    ws = wb.active
    ws.title = "塔位数据"
    ws.merge_cells("A1:A2")
    ws["A1"] = "序号"
    ws.merge_cells("B1:B2")
    ws["B1"] = "工程子项名称"
    ws.merge_cells("C1:C2")
    ws["C1"] = "塔位编号"
    ws.merge_cells("F1:I1")
    ws["F1"] = "接腿长（m）"
    ws["F2"] = "A"
    ws["G2"] = "B"
    ws["H2"] = "C"
    ws["I2"] = "D"
    ws["A3"] = 1
    ws["B3"] = "某某工程1"
    ws["C3"] = "T1"
    ws["F3"] = 4
    ws["G3"] = 4
    bio = BytesIO()
    wb.save(bio)
    return bio.getvalue()


def test_wide_repeated_subheaders_are_not_treated_as_title_block() -> None:
    """宽表子列名重复时，不同文案仍可能 ≤ 非空列/4，不得因此把第 3 行数据收进表头。"""
    wb = openpyxl.Workbook()
    ws = wb.active
    ws.title = "塔位数据"
    labels = ["甲", "乙", "丙", "丁"]
    for index, label in enumerate(labels):
        col = index + 1
        ws.merge_cells(start_row=1, start_column=col, end_row=2, end_column=col)
        ws.cell(1, col, label)
    for group in range(12):
        start = 5 + group * 4
        ws.merge_cells(start_row=1, start_column=start, end_row=1, end_column=start + 3)
        ws.cell(1, start, f"组{group + 1}")
        for offset, sub in enumerate(("A", "B", "C", "D")):
            ws.cell(2, start + offset, sub)
    ws.cell(3, 1, 1)
    ws.cell(3, 5, 4)
    bio = BytesIO()
    wb.save(bio)
    data = bio.getvalue()
    layout = detect_excel_header_layout(data, "塔位数据")
    assert layout.header_rows_0based == (0, 1)
    assert layout.first_data_row_1based == 3
    assert layout.flat_column_names[0] == "甲"
    assert " / 1" not in layout.flat_column_names[0]
    assert layout.flat_column_names[4] == "组1 / A"


def test_two_level_header_does_not_swallow_first_data_row() -> None:
    """纵向合并只跨两行表头时，不得把第 3 行数据收进表头。"""
    data = _workbook_bytes_two_level_header_with_rowspan()
    layout = detect_excel_header_layout(data, "塔位数据")
    assert layout.header_rows_0based == (0, 1)
    assert layout.first_data_row_1based == 3
    assert layout.flat_column_names[0] == "序号"
    assert layout.flat_column_names[5] == "接腿长（m） / A"
    ss = SpreadsheetService()
    df = ss.load_sheet_from_bytes(data, name="book.xlsx", sheet_name="塔位数据")
    assert str(df.iloc[0]["序号"]) == "1"
    assert df.iloc[0]["工程子项名称"] == "某某工程1"


def test_vertical_merge_span_is_header_without_text_judgment() -> None:
    """A1:C2 跨两行，表头就是这两行；第 3 行即使是列名文案，也不再因文案种类被纳入。"""
    data = _workbook_bytes_with_vertical_title_block()
    layout = detect_excel_header_layout(data, "Sheet1")
    assert layout.header_rows_0based == (0, 1)
    assert detect_excel_header_row_0based(data, "Sheet1") == 1
    assert layout.first_data_row_1based == 3
    assert layout.flat_column_names[0] == "2024 年度报表"


def test_vertical_merge_not_starting_row_one_does_not_extend_past_first_block() -> None:
    """第 3 行起的纵向合并不延续；且不会将更下方列名行（第 5 行）纳入表头。"""
    data = _workbook_bytes_with_second_vertical_block_not_from_row_one()
    layout = detect_excel_header_layout(data, "Sheet1")
    assert layout.header_rows_0based == (0, 1)
    assert layout.first_data_row_1based == 3
    assert len(layout.header_rows_0based) < 4


def test_horizontal_merge_on_first_row_does_not_add_header_rows() -> None:
    """同一行内的横向合并不增加表头行数，下一行按数据读取。"""
    data = _workbook_bytes_horizontal_title_only()
    layout = detect_excel_header_layout(data, "Sheet1")
    assert layout.header_rows_0based == (0,)
    assert layout.first_data_row_1based == 2


def test_detect_simple_header_stays_on_first_row() -> None:
    data = _workbook_bytes_simple_header()
    layout = detect_excel_header_layout(data, "Data")
    assert layout.header_rows_0based == (0,)
    assert detect_excel_header_row_0based(data, "Data") == 0


def test_load_sheet_from_bytes_reads_vertical_title_workbook() -> None:
    data = _workbook_bytes_with_vertical_title_block()
    ss = SpreadsheetService()
    df = ss.load_sheet_from_bytes(data, name="book.xlsx", sheet_name="Sheet1")
    assert list(df.columns) == ["2024 年度报表", "2024 年度报表", "2024 年度报表"]
    assert df.iloc[0, 0] == "名称"
    assert df.iloc[1, 0] == "苹果"


def _workbook_bytes_vertical_title_header_data_with_merged_data_row() -> bytes:
    """纵向标题 + 列名 + 首行数据区含横向合并（不应再多吃一行表头）。"""
    wb = openpyxl.Workbook()
    ws = wb.active
    ws.title = "Sheet1"
    ws.merge_cells("A1:C2")
    ws["A1"] = "报表"
    ws["A3"] = "名称"
    ws["B3"] = "数量"
    ws["C3"] = "备注"
    ws.merge_cells("A4:B4")
    ws["A4"] = "苹果"
    ws["C4"] = "红"
    bio = BytesIO()
    wb.save(bio)
    return bio.getvalue()


def test_data_row_horizontal_merge_does_not_extend_header() -> None:
    data = _workbook_bytes_vertical_title_header_data_with_merged_data_row()
    layout = detect_excel_header_layout(data, "Sheet1")
    assert layout.header_rows_0based == (0, 1)
    assert layout.first_data_row_1based == 3
    ss = SpreadsheetService()
    df = ss.load_sheet_from_bytes(data, name="book.xlsx", sheet_name="Sheet1")
    assert df.iloc[0, 0] == "名称"
    assert df.iloc[1, 0] == "苹果"


def _workbook_bytes_horizontal_title_and_grouped_column_header_row() -> bytes:
    """仅横向大标题 + 分组合并列名 → 无纵向合并时只认第 1 行表头。"""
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


def _workbook_bytes_sparse_header_row_with_dense_first_data() -> bytes:
    """表头行非空列少于首行数据、且无纵向合并 → 仍只认 1 行表头。"""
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


def test_horizontal_title_with_grouped_headers_stays_on_first_row() -> None:
    """没有自第 1 行向下的合并时，第 2 行的分组合并不算表头。"""
    data = _workbook_bytes_horizontal_title_and_grouped_column_header_row()
    layout = detect_excel_header_layout(data, "Sheet1")
    assert layout.header_rows_0based == (0,)
    assert layout.first_data_row_1based == 2


def test_horizontal_title_extends_before_dense_first_data() -> None:
    data = _workbook_bytes_sparse_header_row_with_dense_first_data()
    layout = detect_excel_header_layout(data, "Sheet1")
    assert layout.header_rows_0based == (0,)
    assert layout.first_data_row_1based == 2
    ss = SpreadsheetService()
    df = ss.load_sheet_from_bytes(data, name="book.xlsx", sheet_name="Sheet1")
    assert df.iloc[0, 0] == "名称"
    assert df.iloc[1, 0] == "a"


def _workbook_bytes_header_with_sparse_first_data_row() -> bytes:
    """表头行含空列、首行数据更满，且无纵向合并 → 只认第 1 行表头（职称类表格）。"""
    wb = openpyxl.Workbook()
    ws = wb.active
    ws.title = "职称"
    headers = [
        "姓名",
        "身份证",
        "职称或技能",
        "发证单位",
        "职称证编号",
        "职称证发证日期",
        "有效期",
        "级别",
        "专业",
        "备注",
    ]
    for col, name in enumerate(headers, start=1):
        ws.cell(1, col, name)
    ws.cell(2, 1, "陈焯")
    ws.cell(2, 2, "103456197412181023")
    ws.cell(2, 3, "工程师")
    ws.cell(2, 4, "国家电网有限公司")
    ws.cell(2, 5, "GW24201601311757")
    ws.cell(2, 6, "2016年12月")
    ws.cell(2, 7, "2016-12-31")
    ws.cell(2, 8, "中级")
    ws.cell(2, 9, "电气")
    ws.cell(2, 10, "ok")
    ws.cell(2, 11, "附加列11")
    ws.cell(2, 12, "附加列12")
    bio = BytesIO()
    wb.save(bio)
    return bio.getvalue()


def test_sparse_header_row_with_denser_data_does_not_extend_without_vertical_merge() -> None:
    data = _workbook_bytes_header_with_sparse_first_data_row()
    layout = detect_excel_header_layout(data, "职称")
    assert layout.header_rows_0based == (0,)
    assert layout.first_data_row_1based == 2
    assert layout.flat_column_names[0] == "姓名"
    ss = SpreadsheetService()
    df = ss.load_sheet_from_bytes(data, name="book.xlsx", sheet_name="职称")
    assert df.iloc[0]["姓名"] == "陈焯"


def test_load_sheet_preserves_column_names_beyond_column_256() -> None:
    """表头扫描不得截断于 256 列，否则第 257 列起会被误命名为「列257」等占位名。"""
    wb = openpyxl.Workbook()
    ws = wb.active
    ws.title = "Wide"
    ws.cell(1, 256, "字段256")
    ws.cell(1, 257, "字段257")
    ws.cell(2, 256, "a256")
    ws.cell(2, 257, "a257")
    bio = BytesIO()
    wb.save(bio)
    data = bio.getvalue()

    layout = detect_excel_header_layout(data, "Wide")
    assert len(layout.flat_column_names) >= 257
    assert layout.flat_column_names[255] == "字段256"
    assert layout.flat_column_names[256] == "字段257"

    ss = SpreadsheetService()
    df = ss.load_sheet_from_bytes(data, name="wide.xlsx", sheet_name="Wide")
    assert df.columns[255] == "字段256"
    assert df.columns[256] == "字段257"
    assert df.iloc[0, 255] == "a256"
    assert df.iloc[0, 256] == "a257"


def _workbook_bytes_dense_header_with_partial_horizontal_merge() -> bytes:
    """第 1 行为多列表头且仅局部横向合并，第 2 行为数据（含纵向合并）→ 仅 1 行表头。"""
    wb = openpyxl.Workbook()
    ws = wb.active
    ws.title = "班组0"
    headers = ["序号", "文件名", "姓名", "身份证", "角色", "备注", "扩展"]
    for col, name in enumerate(headers, start=1):
        ws.cell(1, col, name)
    ws.merge_cells("F1:G1")
    ws.cell(1, 6, "扩展信息")
    ws.merge_cells("A2:A3")
    ws["A2"] = "包2"
    ws["B2"] = "包2-1陈焯"
    ws["C2"] = "陈焯"
    ws["D2"] = "103456197412181023"
    ws["E2"] = "班长兼指挥"
    ws["F2"] = "ok"
    ws["B3"] = "包2-2李四"
    ws["C3"] = "李四"
    bio = BytesIO()
    wb.save(bio)
    return bio.getvalue()


def test_partial_horizontal_merge_on_dense_header_row_does_not_extend() -> None:
    data = _workbook_bytes_dense_header_with_partial_horizontal_merge()
    layout = detect_excel_header_layout(data, "班组0")
    assert layout.header_rows_0based == (0,)
    assert layout.first_data_row_1based == 2
    ss = SpreadsheetService()
    df = ss.load_sheet_from_bytes(data, name="book.xlsx", sheet_name="班组0")
    assert df.columns[0] == "序号"
    assert df.iloc[0]["序号"] == "包2"


def _workbook_bytes_with_two_horizontal_title_rows() -> bytes:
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
    bio = BytesIO()
    wb.save(bio)
    return bio.getvalue()


def test_stacked_horizontal_titles_do_not_extend_header() -> None:
    """两行都只有横向合并时，表头仍只有第 1 行。"""
    data = _workbook_bytes_with_two_horizontal_title_rows()
    layout = detect_excel_header_layout(data, "Sheet1")
    assert layout.header_rows_0based == (0,)
    assert layout.first_data_row_1based == 2
    assert layout.flat_column_names[0] == "2024 年度报表"


def test_load_sheet_from_bytes_reads_horizontal_title_workbook() -> None:
    data = _workbook_bytes_horizontal_title_only()
    ss = SpreadsheetService()
    df = ss.load_sheet_from_bytes(data, name="book.xlsx", sheet_name="Sheet1")
    assert list(df.columns) == ["2024 年度报表", "2024 年度报表", "2024 年度报表"]
    assert df.iloc[0, 0] == "名称"
    assert df.iloc[1, 0] == "苹果"


def test_load_sheet_does_not_treat_used_range_as_header() -> None:
    """工作表 dimension 覆盖多行时，没有纵向合并就只有第 1 行是表头。"""
    clear_excel_header_layout_cache()
    data = _workbook_bytes_simple_header()
    df = SpreadsheetService().load_sheet_from_bytes(data, name="book.xlsx", sheet_name="Data")
    assert list(df.columns) == ["名称", "数量"]
    assert df.iloc[0, 0] == "梨"
    assert len(df) == 1


def test_load_sheet_from_bytes_reads_vertical_title_workbook_first_row() -> None:
    data = _workbook_bytes_with_vertical_title_block()
    ss = SpreadsheetService()
    df = ss.load_sheet_from_bytes(data, name="book.xlsx", sheet_name="Sheet1")
    assert df.columns[0] == "2024 年度报表"
    assert "名称" not in df.columns[0]
    assert df.iloc[0, 0] == "名称"
    assert df.iloc[1, 0] == "苹果"
