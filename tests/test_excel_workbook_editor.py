"""excel_workbook_editor：openpyxl 路径与公式网格的单元测试（不调用 Excel）。"""

from __future__ import annotations

from io import BytesIO
import zipfile
from unittest.mock import MagicMock, patch
from xml.etree import ElementTree as ET

import openpyxl
import pandas as pd

from fx.services.excel_workbook_editor import (
    apply_sheet_edits_to_workbook_bytes,
    apply_sheet_patch_edits_to_workbook_bytes,
    load_sheet_display_and_formula_state,
    merge_data_only_cached_values_into_dataframe,
    read_formula_grid_for_sheet,
    visible_excel_column_indices_0based,
)

_OOXML_NS = "http://schemas.openxmlformats.org/spreadsheetml/2006/main"


def _inject_formula_cache_into_sheet_xml(data: bytes, sheet_xml_name: str, ref: str, cached_value: str) -> bytes:
    ns = {"x": _OOXML_NS}
    zin = zipfile.ZipFile(BytesIO(data), "r")
    try:
        out = BytesIO()
        with zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED) as zout:
            for info in zin.infolist():
                raw = zin.read(info.filename)
                if info.filename == sheet_xml_name:
                    root = ET.fromstring(raw)
                    cell = root.find(f".//x:c[@r='{ref}']", ns)
                    assert cell is not None
                    value_el = cell.find("x:v", ns)
                    if value_el is None:
                        value_el = ET.SubElement(cell, f"{{{_OOXML_NS}}}v")
                    value_el.text = cached_value
                    raw = ET.tostring(root, encoding="utf-8", xml_declaration=True)
                zout.writestr(info, raw)
        return out.getvalue()
    finally:
        zin.close()


def test_visible_columns_and_formula_grid_roundtrip() -> None:
    wb = openpyxl.Workbook()
    ws = wb.active
    assert ws is not None
    ws.title = "S1"
    ws["A1"] = "x"
    ws["B1"] = "y"
    ws["A2"] = 10
    ws["B2"] = "=A2*2"
    bio = BytesIO()
    wb.save(bio)
    data = bio.getvalue()

    df = pd.read_excel(BytesIO(data), sheet_name="S1", engine="openpyxl")
    nrows, ncols = len(df), len(df.columns)
    vis = visible_excel_column_indices_0based(data, "S1", expected_visible_count=ncols)
    assert len(vis) == ncols
    fg = read_formula_grid_for_sheet(
        data,
        "S1",
        nrows=nrows,
        ncols=ncols,
        visible_excel_cols_0based=vis,
    )
    assert fg[0][0] is None
    assert fg[0][1] is not None and str(fg[0][1]).startswith("=")

    df2 = df.copy()
    df2.iat[0, 0] = 99
    out = apply_sheet_edits_to_workbook_bytes(data, "S1", df2, fg, vis, keep_vba=False)
    wb2 = openpyxl.load_workbook(BytesIO(out))
    ws2 = wb2["S1"]
    assert ws2["A2"].value == 99
    wb2.close()


def test_plain_value_edit_clears_formula_in_apply() -> None:
    wb = openpyxl.Workbook()
    ws = wb.active
    assert ws is not None
    ws.title = "S1"
    ws["A1"] = "a"
    ws["B1"] = "b"
    ws["A2"] = 5
    ws["B2"] = "=A2*3"
    bio = BytesIO()
    wb.save(bio)
    data = bio.getvalue()

    df = pd.read_excel(BytesIO(data), sheet_name="S1", engine="openpyxl")
    nrows, ncols = len(df), len(df.columns)
    vis = visible_excel_column_indices_0based(data, "S1", expected_visible_count=ncols)
    fg_none = [[None for _ in range(ncols)] for _ in range(nrows)]
    df2 = df.copy()
    df2.iat[0, 1] = 42
    out = apply_sheet_edits_to_workbook_bytes(data, "S1", df2, fg_none, vis, keep_vba=False)
    wb2 = openpyxl.load_workbook(BytesIO(out), data_only=False)
    try:
        ws2 = wb2["S1"]
        assert ws2["B2"].value == 42
        assert ws2["B2"].data_type != "f"
    finally:
        wb2.close()


def test_merge_data_only_fills_formula_cells_with_cached_values() -> None:
    """Excel 保存的缓存值在 ``data_only=True`` 下可读时，合并后应写入展示用 DataFrame。"""
    df = pd.DataFrame([[10, float("nan")]], columns=["x", "y"])
    formula_grid: list[list[str | None]] = [[None, "=A2*2"]]
    vis = [0, 1]

    def cell_impl(row: int, column: int) -> MagicMock:
        c = MagicMock()
        if row == 2 and column == 1:
            c.value = 10
        elif row == 2 and column == 2:
            c.value = 20
        else:
            c.value = None
        return c

    mock_ws = MagicMock()
    mock_ws.cell.side_effect = cell_impl
    mock_wb = MagicMock()
    mock_wb.__getitem__.return_value = mock_ws

    with patch("fx.services.excel_workbook_editor.openpyxl.load_workbook", return_value=mock_wb):
        out = merge_data_only_cached_values_into_dataframe(df, b"x", "S1", vis, formula_grid)

    assert out.iat[0, 0] == "10"
    assert out.iat[0, 1] == "20"
    mock_wb.close.assert_called_once()


def test_merge_data_only_keeps_formula_text_when_cache_missing() -> None:
    """openpyxl 写公式后没有计算缓存时，公式格仍应有可展示/可生成模板的数据。"""
    df = pd.DataFrame([[10, "=A2*2"]], columns=["x", "y"])
    formula_grid: list[list[str | None]] = [[None, "=A2*2"]]
    vis = [0, 1]

    def cell_impl(row: int, column: int) -> MagicMock:
        c = MagicMock()
        if row == 2 and column == 1:
            c.value = 10
        elif row == 2 and column == 2:
            c.value = None
            c.data_type = "n"
        else:
            c.value = None
        return c

    mock_ws = MagicMock()
    mock_ws.cell.side_effect = cell_impl
    mock_wb = MagicMock()
    mock_wb.__getitem__.return_value = mock_ws

    with patch("fx.services.excel_workbook_editor.openpyxl.load_workbook", return_value=mock_wb):
        out = merge_data_only_cached_values_into_dataframe(df, b"x", "S1", vis, formula_grid)

    assert out.iat[0, 1] == "=A2*2"
    mock_wb.close.assert_called_once()


def test_merge_data_only_treats_empty_string_as_missing_for_formula_cells() -> None:
    """pandas 读 Excel 公式格时若返回空串，仍应回填公式文本而不是显示为空。"""
    df = pd.DataFrame([[10, ""]], columns=["x", "y"])
    formula_grid: list[list[str | None]] = [[None, "=A2*2"]]
    vis = [0, 1]

    def cell_impl(row: int, column: int) -> MagicMock:
        c = MagicMock()
        if row == 2 and column == 1:
            c.value = 10
        elif row == 2 and column == 2:
            c.value = None
            c.data_type = "n"
        else:
            c.value = None
        return c

    mock_ws = MagicMock()
    mock_ws.cell.side_effect = cell_impl
    mock_wb = MagicMock()
    mock_wb.__getitem__.return_value = mock_ws

    with patch("fx.services.excel_workbook_editor.openpyxl.load_workbook", return_value=mock_wb):
        out = merge_data_only_cached_values_into_dataframe(df, b"x", "S1", vis, formula_grid)

    assert out.iat[0, 1] == "=A2*2"
    mock_wb.close.assert_called_once()


def test_saved_formula_cell_reload_still_shows_formula_text_when_cache_missing() -> None:
    """编辑其它格并保存后，公式若无缓存也应在重新加载时显示公式文本而不是空白。"""
    wb = openpyxl.Workbook()
    ws = wb.active
    assert ws is not None
    ws.title = "S1"
    ws["A1"] = "x"
    ws["B1"] = "y"
    ws["A2"] = 10
    ws["B2"] = "=A2*2"
    bio = BytesIO()
    wb.save(bio)
    data = bio.getvalue()

    df = pd.read_excel(BytesIO(data), sheet_name="S1", engine="openpyxl")
    nrows, ncols = len(df), len(df.columns)
    vis = visible_excel_column_indices_0based(data, "S1", expected_visible_count=ncols)
    fg = read_formula_grid_for_sheet(
        data,
        "S1",
        nrows=nrows,
        ncols=ncols,
        visible_excel_cols_0based=vis,
    )

    df2 = df.copy()
    df2.iat[0, 0] = 99
    out = apply_sheet_edits_to_workbook_bytes(data, "S1", df2, fg, vis, keep_vba=False)

    wb2 = openpyxl.load_workbook(BytesIO(out), data_only=False)
    try:
        assert wb2["S1"]["B2"].value == "=A2*2"
    finally:
        wb2.close()

    df3, fg3, _vis3 = load_sheet_display_and_formula_state(
        out,
        sheet_name="S1",
        name="t.xlsx",
        file_format_hint=".xlsx",
    )
    assert fg3[0][1] == "=A2*2"
    assert df3.iat[0, 1] == "=A2*2"


def test_patch_save_preserves_untouched_formula_cached_value_on_same_sheet() -> None:
    wb = openpyxl.Workbook()
    ws = wb.active
    assert ws is not None
    ws.title = "S1"
    ws["A1"] = "x"
    ws["B1"] = "y"
    ws["A2"] = 10
    ws["B2"] = "=A2*2"
    bio = BytesIO()
    wb.save(bio)
    data = _inject_formula_cache_into_sheet_xml(bio.getvalue(), "xl/worksheets/sheet1.xml", "B2", "20")

    df = pd.read_excel(BytesIO(data), sheet_name="S1", engine="openpyxl")
    nrows, ncols = len(df), len(df.columns)
    vis = visible_excel_column_indices_0based(data, "S1", expected_visible_count=ncols)
    fg = read_formula_grid_for_sheet(
        data,
        "S1",
        nrows=nrows,
        ncols=ncols,
        visible_excel_cols_0based=vis,
    )
    df2 = df.copy()
    df2.iat[0, 0] = 99

    out = apply_sheet_patch_edits_to_workbook_bytes(
        data,
        "S1",
        df2,
        fg,
        vis,
        {(0, 0)},
        keep_vba=False,
    )

    wb_formula = openpyxl.load_workbook(BytesIO(out), data_only=False)
    try:
        assert wb_formula["S1"]["B2"].value == "=A2*2"
    finally:
        wb_formula.close()

    wb_cache = openpyxl.load_workbook(BytesIO(out), data_only=True)
    try:
        assert wb_cache["S1"]["B2"].value == 20
    finally:
        wb_cache.close()


def test_patch_save_preserves_untouched_formula_cached_value_on_other_sheet() -> None:
    wb = openpyxl.Workbook()
    ws1 = wb.active
    assert ws1 is not None
    ws1.title = "Input"
    ws1["A1"] = "x"
    ws1["A2"] = 10
    ws2 = wb.create_sheet("Calc")
    ws2["A1"] = "y"
    ws2["A2"] = "=Input!A2*2"
    bio = BytesIO()
    wb.save(bio)
    data = _inject_formula_cache_into_sheet_xml(bio.getvalue(), "xl/worksheets/sheet2.xml", "A2", "20")

    df = pd.read_excel(BytesIO(data), sheet_name="Input", engine="openpyxl")
    nrows, ncols = len(df), len(df.columns)
    vis = visible_excel_column_indices_0based(data, "Input", expected_visible_count=ncols)
    fg = read_formula_grid_for_sheet(
        data,
        "Input",
        nrows=nrows,
        ncols=ncols,
        visible_excel_cols_0based=vis,
    )
    df2 = df.copy()
    df2.iat[0, 0] = 99

    out = apply_sheet_patch_edits_to_workbook_bytes(
        data,
        "Input",
        df2,
        fg,
        vis,
        {(0, 0)},
        keep_vba=False,
    )

    wb_cache = openpyxl.load_workbook(BytesIO(out), data_only=True)
    try:
        assert wb_cache["Calc"]["A2"].value == 20
    finally:
        wb_cache.close()


def test_patch_save_preserves_string_formula_cache_type_for_reload() -> None:
    wb = openpyxl.Workbook()
    ws = wb.active
    assert ws is not None
    ws.title = "S1"
    ws["A1"] = "tpl"
    ws["B1"] = "out"
    ws["A2"] = "x"
    ws["B2"] = "=A2"
    bio = BytesIO()
    wb.save(bio)
    data = _inject_formula_cache_into_sheet_xml(bio.getvalue(), "xl/worksheets/sheet1.xml", "B2", "D:/创新/目标.docx")

    # 将公式缓存格显式标成字符串类型，模拟 Excel 真实保存的字符串结果。
    zin = zipfile.ZipFile(BytesIO(data), "r")
    try:
        out = BytesIO()
        with zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED) as zout:
            for info in zin.infolist():
                raw = zin.read(info.filename)
                if info.filename == "xl/worksheets/sheet1.xml":
                    root = ET.fromstring(raw)
                    cell = root.find(f".//x:c[@r='B2']", {"x": _OOXML_NS})
                    assert cell is not None
                    cell.attrib["t"] = "str"
                    raw = ET.tostring(root, encoding="utf-8", xml_declaration=True)
                zout.writestr(info, raw)
        data = out.getvalue()
    finally:
        zin.close()

    df = pd.read_excel(BytesIO(data), sheet_name="S1", engine="openpyxl", dtype=str)
    nrows, ncols = len(df), len(df.columns)
    vis = visible_excel_column_indices_0based(data, "S1", expected_visible_count=ncols)
    fg = read_formula_grid_for_sheet(
        data,
        "S1",
        nrows=nrows,
        ncols=ncols,
        visible_excel_cols_0based=vis,
    )
    df2 = df.copy()
    df2.iat[0, 0] = "y"

    out = apply_sheet_patch_edits_to_workbook_bytes(
        data,
        "S1",
        df2,
        fg,
        vis,
        {(0, 0)},
        keep_vba=False,
    )

    # 若未恢复 t=\"str\"，这里会在加载时尝试把字符串缓存转成 float 并报错。
    wb_cache = openpyxl.load_workbook(BytesIO(out), data_only=True)
    try:
        assert wb_cache["S1"]["B2"].value == "D:/创新/目标.docx"
    finally:
        wb_cache.close()

