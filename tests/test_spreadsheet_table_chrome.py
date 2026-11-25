"""表格行勾选外壳：全选按钮三态、批量勾选与全表自适应的安全上限文案。"""

from __future__ import annotations

import pandas as pd
import pytest
from PySide6.QtCore import QEventLoop, Qt, QSortFilterProxyModel, QTimer
from PySide6.QtWidgets import QTableView

from fx.ui.models.dataframe_table_model import DataFrameTableModel
from fx.ui.qt_lifetime import is_alive
from fx.ui.tabs.spreadsheet_table_chrome import (
    RowSelectionHeader,
    SpreadsheetTableChrome,
    TableChromeSink,
    autofit_all_warning,
)
from fx.ui.tabs.spreadsheet_tab import SpreadsheetTab


class _FakeSheet:
    """外壳只需要状态栏与汇总行两个回写入口。"""

    def __init__(self) -> None:
        self.statuses: list[tuple[str, int]] = []
        self.summary_updates = 0
        self.header_switches = 0

    def emit_status(self, message: str, timeout_ms: int) -> None:
        self.statuses.append((message, timeout_ms))

    def update_preview_status(self) -> None:
        self.summary_updates += 1

    def schedule_header_interactive_switch(self) -> None:
        self.header_switches += 1


@pytest.fixture
def chrome(qtbot) -> tuple[SpreadsheetTableChrome, QTableView, DataFrameTableModel, _FakeSheet]:  # noqa: ANN001
    model = DataFrameTableModel(read_only=True)
    model.set_dataframe(pd.DataFrame({"A": [1, 2, 3], "B": ["x", "y", "z"]}))
    table = QTableView()
    qtbot.addWidget(table)
    proxy = QSortFilterProxyModel(table)
    proxy.setSourceModel(model)
    table.setModel(proxy)
    sheet = _FakeSheet()
    return SpreadsheetTableChrome(table, model, proxy, sheet), table, model, sheet


def test_spreadsheet_tab_satisfies_table_chrome_sink() -> None:
    missing = [name for name in TableChromeSink.__protocol_attrs__ if not hasattr(SpreadsheetTab, name)]
    assert missing == []


def test_row_header_is_installed_on_the_table(chrome) -> None:  # noqa: ANN001
    _, table, model, _ = chrome
    header = table.verticalHeader()
    assert isinstance(header, RowSelectionHeader)
    assert header.count() == model.rowCount()


def test_corner_click_checks_and_unchecks_every_row(chrome) -> None:  # noqa: ANN001
    view_chrome, _, model, sheet = chrome
    view_chrome.corner.click()
    assert model.checked_count() == 3
    assert view_chrome.corner.checkState() == Qt.CheckState.Checked
    assert sheet.statuses[-1] == ("已全选当前数据", 2000)

    view_chrome.corner.click()
    assert model.checked_count() == 0
    assert view_chrome.corner.checkState() == Qt.CheckState.Unchecked
    assert sheet.statuses[-1] == ("已取消全选", 2000)
    assert sheet.summary_updates >= 4


def test_partial_selection_shows_tristate(chrome) -> None:  # noqa: ANN001
    view_chrome, _, model, sheet = chrome
    model.toggle_row_checked(1)
    view_chrome.refresh_geometry()
    assert view_chrome.corner.checkState() == Qt.CheckState.PartiallyChecked
    assert "部分选中" in view_chrome.corner.toolTip()
    assert sheet.summary_updates >= 1


def test_header_state_change_refreshes_corner_and_summary(chrome) -> None:  # noqa: ANN001
    view_chrome, _, model, sheet = chrome
    before = sheet.summary_updates
    model.toggle_row_checked(0)
    assert sheet.summary_updates > before
    assert view_chrome.corner.checkState() == Qt.CheckState.PartiallyChecked


def test_autofit_all_warning_tells_the_user_why_it_was_skipped() -> None:
    too_many_columns = autofit_all_warning(65, 1)
    assert too_many_columns is not None and too_many_columns[1] == 7000
    assert "65 列" in too_many_columns[0]

    too_many_cells = autofit_all_warning(8, 600)
    assert too_many_cells is not None and too_many_cells[1] == 9000
    assert "4800 格" in too_many_cells[0]

    assert autofit_all_warning(3, 10) is None


def test_shell_callbacks_stop_after_the_table_is_deleted(qtbot) -> None:
    """表格随旧 Tab 销毁后，外壳的回写入口全部短路，不再制造事件循环异常。"""
    model = DataFrameTableModel(read_only=True)
    model.set_dataframe(pd.DataFrame({"A": [1, 2]}))
    table = QTableView()
    proxy = QSortFilterProxyModel(table)
    proxy.setSourceModel(model)
    table.setModel(proxy)
    sheet = _FakeSheet()
    shell = SpreadsheetTableChrome(table, model, proxy, sheet)

    table.deleteLater()
    loop = QEventLoop()
    QTimer.singleShot(50, loop.quit)
    loop.exec()
    assert not is_alive(table)

    shell.refresh_geometry()
    shell.on_header_state_changed()
    qtbot.wait(20)
    assert sheet.summary_updates == 0
