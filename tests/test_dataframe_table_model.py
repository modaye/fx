"""DataFrameTableModel 的脏单元格与公式过时状态测试。"""

from __future__ import annotations

import pandas as pd
from PySide6.QtCore import Qt

from fx.ui.models.dataframe_table_model import DataFrameTableModel


def test_formula_edit_tracks_dirty_cell_and_stale_state() -> None:
    model = DataFrameTableModel(pd.DataFrame([["10"]], columns=["x"]), editable_columns={"x"})
    idx = model.index(0, 0)

    assert model.setData(idx, "=1+2", Qt.ItemDataRole.EditRole)
    assert model.is_dirty is True
    assert model.dirty_cells() == [(0, 0)]
    assert model.stale_formula_count() == 1
    assert model.data(idx, Qt.ItemDataRole.EditRole) == "=1+2"
    assert "可能已过时" in str(model.data(idx, Qt.ItemDataRole.ToolTipRole))


def test_mark_all_formula_cells_stale_marks_loaded_formula_positions() -> None:
    df = pd.DataFrame([["10", "20"], ["11", "22"]], columns=["a", "b"])
    formula_grid = [
        [None, "=A2*2"],
        [None, "=A3*2"],
    ]
    model = DataFrameTableModel()
    model.set_dataframe(df, formula_grid=formula_grid)

    model.mark_all_formula_cells_stale()

    assert model.stale_formula_count() == 2
    tooltip = str(model.data(model.index(0, 1), Qt.ItemDataRole.ToolTipRole))
    assert "公式: =A2*2" in tooltip
    assert "可能已过时" in tooltip


def test_set_dirty_false_clears_dirty_cells_only() -> None:
    model = DataFrameTableModel(pd.DataFrame([["10"]], columns=["x"]), editable_columns={"x"})
    idx = model.index(0, 0)
    assert model.setData(idx, "=1+2", Qt.ItemDataRole.EditRole)

    model.set_dirty(False)

    assert model.is_dirty is False
    assert model.dirty_cells() == []
    assert model.stale_formula_count() == 1
