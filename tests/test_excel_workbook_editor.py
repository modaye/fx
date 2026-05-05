"""excel_workbook_editor：openpyxl 路径与公式网格的单元测试（不调用 Excel）。"""

from __future__ import annotations

from io import BytesIO
from unittest.mock import MagicMock, patch

import openpyxl
import pandas as pd

from fx.services.excel_workbook_editor import (
    apply_sheet_edits_to_workbook_bytes,
    merge_data_only_cached_values_into_dataframe,
    read_formula_grid_for_sheet,
    visible_excel_column_indices_0based,
)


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

