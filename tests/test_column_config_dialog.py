"""列配置对话框：列宽自适应与全选逻辑。"""

from __future__ import annotations

import pytest

from fx.ui.dialogs.column_config_dialog import ColumnConfigDialog


@pytest.fixture
def qapp():  # noqa: ARG001
    from PySide6.QtWidgets import QApplication

    app = QApplication.instance()
    if app is None:
        app = QApplication([])
    return app


class TestColumnConfigDialog:
    def test_autofit_defaults_to_first_five_visible(self, qapp) -> None:  # noqa: ARG002
        cols = [f"c{i}" for i in range(8)]
        dlg = ColumnConfigDialog(
            cols,
            visible_columns=cols,
            visible_only=True,
            enable_autofit=True,
        )
        assert dlg._autofit == {"c0", "c1", "c2", "c3", "c4"}

    def test_accept_returns_autofit_subset(self, qapp) -> None:  # noqa: ARG002
        cols = ["A", "B", "C"]
        dlg = ColumnConfigDialog(
            cols,
            visible_columns=cols,
            autofit_columns=["A", "C"],
            visible_only=True,
            enable_autofit=True,
        )
        dlg._accept()
        assert dlg.visible_columns == cols
        assert dlg.autofit_columns == ["A", "C"]
