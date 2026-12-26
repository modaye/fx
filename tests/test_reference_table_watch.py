"""表格变化后，引用目录刷新要扫到当前全部分栏。"""

from __future__ import annotations

from PySide6.QtCore import QObject, Signal
from PySide6.QtWidgets import QApplication, QMainWindow, QTabWidget, QWidget

from fx.core.vfs.service import ROOT_NODE_ID, VirtualFsService
from fx.ui.file_icon_registry import build_default_file_icon_registry
from fx.ui.reference_table_watch import watch_spreadsheet_tab
from fx.ui.tabs.folder_browse_tab import FolderBrowseTab


class _Model(QObject):
    dataChanged = Signal()
    modelReset = Signal()


class _Sheet(QWidget):
    def __init__(self, node_id: str) -> None:
        super().__init__()
        self.node_id = node_id
        self._model = _Model()

    def rows_still_loading(self) -> bool:
        return False

    def active_sheet_name(self) -> str:
        return "表1"

    def preview_dataframe(self):
        import pandas as pd

        return pd.DataFrame({"a": ["1"]})


class _Host(QMainWindow):
    def vfs_tree_model(self):
        return None


def test_watch_rescans_groups_added_after_open(
    vfs: VirtualFsService,
    qapp: QApplication,
    qtbot,
) -> None:
    """先开表再分栏时，后出现的那一栏里的引用目录也要刷新。"""
    folder = vfs.create_folder(ROOT_NODE_ID, "引用")
    host = _Host()
    sheet = _Sheet("table-1")
    primary = QTabWidget()
    secondary = QTabWidget()
    groups: list[QTabWidget] = [primary]
    browse = FolderBrowseTab(
        folder.id,
        vfs,
        build_default_file_icon_registry(),
        host,  # type: ignore[arg-type]
        projection_anchor=folder.id,
    )
    refreshed: list[str] = []
    browse.refresh_if_bound = lambda table_id: refreshed.append(table_id)  # type: ignore[method-assign]

    watch_spreadsheet_tab(sheet, host, lambda: groups)  # type: ignore[arg-type]
    groups.append(secondary)
    secondary.addTab(browse, "引用")
    sheet._model.modelReset.emit()
    qtbot.waitUntil(lambda: refreshed == ["table-1"], timeout=2000)
    qapp.processEvents()
