"""表格页装配后的端到端预览：真实工作簿经后台线程加载、列配置与行勾选落在同一个 Tab 上。

列宽策略、加载编排、行头外壳都拆到了各自模块，这里只验证 ``SpreadsheetTab`` 把它们装成
仍然可用的预览页：数据真的进表、勾选真的进模型、切换工作表不残留上一张表的状态。
"""

from __future__ import annotations

from collections.abc import Iterator
from io import BytesIO
from pathlib import Path

import pytest
from openpyxl import Workbook
from PySide6.QtCore import Qt
from PySide6.QtWidgets import QTableView

from fx.services.virtual_fs import ROOT_NODE_ID
from fx.services.workspace_registry import AppPaths, WorkspaceRegistryService
from fx.ui.main_window import MainWindow
from fx.ui.tabs.spreadsheet_tab import SpreadsheetTab
from fx.ui.tabs.spreadsheet_table_chrome import RowSelectionHeader


@pytest.fixture
def window(tmp_path: Path, qapp) -> Iterator[MainWindow]:  # noqa: ARG001
    app_paths = AppPaths(tmp_path / "appdata")
    registry = WorkspaceRegistryService(app_paths)
    main = MainWindow(app_paths, registry.ensure_active_workspace("表格预览"))
    try:
        yield main
    finally:
        main.workspace.close()
        main.deleteLater()


def _workbook_with_rows() -> bytes:
    wb = Workbook()
    sheet = wb.active
    sheet.title = "甲表"
    sheet.append(["名称", "数量", "金额"])
    for row in (("苹果", 2, 12.5), ("梨", 3, 9.0), ("桃", 1, 6.5)):
        sheet.append(list(row))
    other = wb.create_sheet("乙表")
    other.append(["项目", "备注"])
    other.append(["运费", "到付"])
    buf = BytesIO()
    wb.save(buf)
    return buf.getvalue()


def _open_sheet(window: MainWindow, qtbot, sheet_name: str) -> SpreadsheetTab:
    vfs = window.workspace.require_vfs()
    node = vfs.create_file(ROOT_NODE_ID, "台账.xlsx", _workbook_with_rows())
    window.document_area.open_excel_sheet_tab(node.id, sheet_name)
    tab = window.document_area.tabs.widget(1)
    assert isinstance(tab, SpreadsheetTab)
    qtbot.waitUntil(lambda: tab.has_loaded_rows, timeout=20_000)
    return tab


def test_loaded_rows_land_in_the_preview_model(window: MainWindow, qtbot) -> None:
    tab = _open_sheet(window, qtbot, "甲表")
    assert tab.preview_headers() == ["名称", "数量", "金额"]
    assert len(tab.preview_dataframe()) == 3
    assert not tab.rows_still_loading()
    assert tab.source_sha256()
    assert tab.active_sheet_name() == "甲表"


def test_table_view_keeps_row_check_header_and_corner_toggle(window: MainWindow, qtbot) -> None:
    tab = _open_sheet(window, qtbot, "甲表")
    table = tab.findChild(QTableView)
    assert table is not None
    assert isinstance(table.verticalHeader(), RowSelectionHeader)

    corner = tab._chrome.corner  # noqa: SLF001
    assert corner.checkState() != Qt.CheckState.Checked
    corner.click()
    assert tab.checked_source_rows() == [0, 1, 2]
    assert corner.checkState() == Qt.CheckState.Checked

    corner.click()
    assert tab.checked_source_rows() == []


def test_switching_sheet_reloads_preview_without_stale_rows(window: MainWindow, qtbot) -> None:
    tab = _open_sheet(window, qtbot, "甲表")
    vfs = window.workspace.require_vfs()
    node_id = tab.node_id
    window.document_area.replace_spreadsheet_preview_sheet(tab, "乙表")
    new_tab = window.document_area.tabs.widget(1)
    assert isinstance(new_tab, SpreadsheetTab)
    assert new_tab is not tab
    qtbot.waitUntil(lambda: new_tab.has_loaded_rows, timeout=20_000)
    assert new_tab.preview_headers() == ["项目", "备注"]
    assert len(new_tab.preview_dataframe()) == 1
    assert new_tab.active_sheet_name() == "乙表"
    assert new_tab.output_parent_id() == vfs.get(node_id).parent_id
