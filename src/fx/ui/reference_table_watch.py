"""表格页内容变化时，刷新绑定它的引用目录。

预览表目前可能是只读的。这里仍然听模型的重置和单元格变化：外部保存后重新载入、
以及以后若打开单元格编辑，引用目录都会跟着当前表走。截断加载尚未完成时不采用内存快照，
避免只用前几行去匹配。
"""

from __future__ import annotations

from collections.abc import Callable, Sequence

from PySide6.QtCore import QTimer
from PySide6.QtWidgets import QTabWidget

from fx.core.vfs.reference_live_table import live_tables
from fx.presentation.ports.host import HostShell
from fx.ui.tabs.folder_browse_tab import FolderBrowseTab
from fx.ui.tabs.spreadsheet_tab import SpreadsheetTab

TabGroupsSource = QTabWidget | Sequence[QTabWidget] | Callable[[], Sequence[QTabWidget]]


def _current_tab_groups(tabs: TabGroupsSource) -> list[QTabWidget]:
    """刷新当下再取标签组，避免分栏或挪页之后还拿着打开时的旧列表。"""
    if callable(tabs):
        return list(tabs())
    if isinstance(tabs, (list, tuple)):
        return list(tabs)
    return [tabs]


def watch_spreadsheet_tab(
    tab: SpreadsheetTab,
    host: HostShell,
    tabs: TabGroupsSource,
) -> None:
    """把一张已经建好的表格页接到引用目录刷新上。重复调用无效果。"""
    if tab.property("fx_reference_watch"):
        return
    model = getattr(tab, "_model", None)
    if model is None:
        return
    tab.setProperty("fx_reference_watch", True)
    timer = QTimer(tab)
    timer.setSingleShot(True)
    timer.setInterval(200)

    def publish() -> None:
        if tab.rows_still_loading():
            live_tables().clear_node(tab.node_id)
            return
        sheet = tab.active_sheet_name().strip()
        if not sheet:
            return
        live_tables().publish_frame(tab.node_id, sheet, tab.preview_dataframe())

    def refresh() -> None:
        tree = host.vfs_tree_model()
        if tree is not None:
            tree.refresh_references_for_table(tab.node_id)
        for group in _current_tab_groups(tabs):
            for index in range(group.count()):
                widget = group.widget(index)
                if isinstance(widget, FolderBrowseTab):
                    widget.refresh_if_bound(tab.node_id)

    def kick(*_args: object) -> None:
        timer.start()

    def flush() -> None:
        publish()
        refresh()

    timer.timeout.connect(flush)
    model.dataChanged.connect(kick)
    model.modelReset.connect(kick)
    node_id = tab.node_id
    tab.destroyed.connect(lambda *_args, nid=node_id: live_tables().clear_node(nid))


__all__ = ["watch_spreadsheet_tab"]
