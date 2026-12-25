"""预览截行时按工作表是否声明 dimension 选择读取引擎。"""

from __future__ import annotations

from io import BytesIO

import pandas as pd
import pytest
from openpyxl import Workbook

from fx.core.document.excel import reader as excel_reader
from fx.core.document.excel.header import clear_excel_header_layout_cache
from fx.core.document.excel.ooxml import chunk_has_dimension_before_sheet_data
from fx.core.document.excel.service import SpreadsheetService


def _workbook_bytes(*, write_only: bool) -> bytes:
    """两列文本表。普通工作簿带 dimension，write_only 不写该标记。"""
    wb = Workbook(write_only=write_only)
    if write_only:
        ws = wb.create_sheet("Data")
        ws.append(["名称", "数量"])
        ws.append(["梨", "3"])
    else:
        ws = wb.active
        ws.title = "Data"
        ws["A1"] = "名称"
        ws["B1"] = "数量"
        ws["A2"] = "梨"
        ws["B2"] = "3"
    bio = BytesIO()
    wb.save(bio)
    return bio.getvalue()


def _tall_workbook_bytes(rows: int) -> bytes:
    """够长的表：截行能省下大部分解析，预览该用能提前停的引擎。"""
    wb = Workbook()
    ws = wb.active
    ws.title = "Data"
    ws["A1"] = "名称"
    ws["B1"] = "数量"
    for row in range(2, rows + 2):
        ws.cell(row=row, column=1, value=f"行{row}")
        ws.cell(row=row, column=2, value=row)
    bio = BytesIO()
    wb.save(bio)
    return bio.getvalue()


def _spy_read_excel(monkeypatch: pytest.MonkeyPatch, *, fail_openpyxl: bool = False) -> list[str]:
    """记录 ``read_excel`` 实际使用的引擎，并转调原来的实现。"""
    engines: list[str] = []
    real = excel_reader.pd.read_excel

    def spy(*args, **kwargs):  # noqa: ANN002, ANN003
        engine = str(kwargs.get("engine"))
        engines.append(engine)
        if fail_openpyxl and engine == "openpyxl":
            msg = "openpyxl failed"
            raise RuntimeError(msg)
        return real(*args, **kwargs)

    monkeypatch.setattr(excel_reader.pd, "read_excel", spy)
    return engines


def test_chunk_detects_dimension_before_sheet_data() -> None:
    assert chunk_has_dimension_before_sheet_data(b'<dimension ref="A1:B2"/><sheetData>')
    assert chunk_has_dimension_before_sheet_data(b'<x:dimension ref="A1:B2"/>')
    assert not chunk_has_dimension_before_sheet_data(b"<sheetData><dimension")
    assert not chunk_has_dimension_before_sheet_data(b"<sheetData>")


def test_limited_read_uses_openpyxl_when_dimension_is_present(monkeypatch: pytest.MonkeyPatch) -> None:
    clear_excel_header_layout_cache()
    engines = _spy_read_excel(monkeypatch)
    data = _workbook_bytes(write_only=False)
    frame = SpreadsheetService().load_sheet_from_bytes(
        data,
        name="book.xlsx",
        sheet_name="Data",
        max_data_rows=200,
    )
    # 两行的小表截不出东西，留在一次扫描更快的 calamine。
    assert engines == ["calamine"]
    assert list(frame.columns) == ["名称", "数量"]
    assert frame.iloc[0].tolist() == ["梨", "3"]


def test_full_read_stays_on_calamine_when_dimension_is_present(monkeypatch: pytest.MonkeyPatch) -> None:
    clear_excel_header_layout_cache()
    engines = _spy_read_excel(monkeypatch)
    data = _workbook_bytes(write_only=False)
    frame = SpreadsheetService().load_sheet_from_bytes(data, name="book.xlsx", sheet_name="Data")
    assert engines == ["calamine"]
    assert frame.iloc[0].tolist() == ["梨", "3"]


def test_limited_read_without_dimension_stays_on_calamine(monkeypatch: pytest.MonkeyPatch) -> None:
    clear_excel_header_layout_cache()
    engines = _spy_read_excel(monkeypatch)
    data = _workbook_bytes(write_only=True)
    frame = SpreadsheetService().load_sheet_from_bytes(
        data,
        name="book.xlsx",
        sheet_name="Data",
        max_data_rows=200,
    )
    assert engines == ["calamine"]
    assert frame.iloc[0].tolist() == ["梨", "3"]


def test_limited_read_falls_back_to_calamine_when_openpyxl_fails(monkeypatch: pytest.MonkeyPatch) -> None:
    clear_excel_header_layout_cache()
    engines = _spy_read_excel(monkeypatch, fail_openpyxl=True)
    data = _tall_workbook_bytes(rows=1200)
    frame = SpreadsheetService().load_sheet_from_bytes(
        data,
        name="book.xlsx",
        sheet_name="Data",
        max_data_rows=200,
    )
    assert engines == ["openpyxl", "calamine"]
    assert frame.iloc[0].tolist() == ["行2", "2"]


def test_preview_and_full_load_agree_on_a_small_sheet() -> None:
    clear_excel_header_layout_cache()
    data = _workbook_bytes(write_only=False)
    service = SpreadsheetService()
    preview = service.load_sheet_from_bytes(
        data,
        name="book.xlsx",
        sheet_name="Data",
        max_data_rows=200,
    )
    clear_excel_header_layout_cache()
    full = service.load_sheet_from_bytes(data, name="book.xlsx", sheet_name="Data")
    pd.testing.assert_frame_equal(preview.reset_index(drop=True), full.reset_index(drop=True))
