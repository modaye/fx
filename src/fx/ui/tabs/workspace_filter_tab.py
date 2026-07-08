"""工作空间全局文件筛选 Tab：继承 :class:`~fx.ui.tabs.folder_browse_tab.FolderBrowseTab` 的表格与右键菜单。"""

from __future__ import annotations

from typing import Any

from PySide6.QtCore import QAbstractTableModel, QModelIndex, QTimer, Qt
from PySide6.QtWidgets import QApplication, QHeaderView, QWidget

from fx.domain.dtos import NodeDTO
from fx.services.directory_visibility import DirectoryVisibilityPolicy
from fx.services.virtual_fs import ROOT_NODE_ID, VirtualFsService
from fx.services.workspace_search_catalog import WorkspaceSearchCatalog
from fx.ui.action_registry import ActionRegistry
from fx.ui.file_icon_registry import FileIconRegistry
from fx.ui.tabs.folder_browse_tab import (
    FolderBrowseTab,
    _format_local_datetime,
    _human_size,
    _type_label,
)


class _WorkspaceSearchTableModel(QAbstractTableModel):
    """工作空间内全部节点扁平行列表（名称子串筛选、列头排序）。"""

    HEADERS = ["名称", "所在文件夹", "类型", "大小", "修改时间"]

    def __init__(
        self,
        vfs: VirtualFsService,
        icons: FileIconRegistry,
        *,
        directory_visibility: DirectoryVisibilityPolicy | None = None,
    ) -> None:
        super().__init__()
        self._vfs = vfs
        self._icons = icons
        self._visibility = directory_visibility
        self._filter_lower: str = ""
        self._sort_column: int | None = None
        self._sort_order = Qt.SortOrder.AscendingOrder
        self._catalog: WorkspaceSearchCatalog | None = None
        self._rows: list[NodeDTO] = []
        self.reload_workspace()

    def reload_workspace(self) -> None:
        """自 VFS 子树重建节点列表（不重置当前筛选关键字）。"""
        self.beginResetModel()
        self._catalog = WorkspaceSearchCatalog.build(
            self._vfs,
            directory_visibility=self._visibility,
        )
        self._apply_filter()
        self.endResetModel()

    def set_name_filter(self, text: str) -> None:
        """按名称子串过滤（不区分大小写）。"""
        new_filter = text.strip().lower()
        if new_filter == self._filter_lower:
            return
        self.layoutAboutToBeChanged.emit()
        self._filter_lower = new_filter
        self._apply_filter()
        self.layoutChanged.emit()

    def set_directory_visibility(self, policy: DirectoryVisibilityPolicy | None) -> None:
        self._visibility = policy

    def clear_column_sort(self) -> None:
        if self._sort_column is None:
            return
        self.layoutAboutToBeChanged.emit()
        self._sort_column = None
        self._sort_order = Qt.SortOrder.AscendingOrder
        self._apply_filter()
        self.layoutChanged.emit()

    def sort(self, column: int, order: Qt.SortOrder = Qt.SortOrder.AscendingOrder) -> None:
        if column < 0:
            self.clear_column_sort()
            return
        self.layoutAboutToBeChanged.emit()
        self._sort_column = column
        self._sort_order = order
        self._apply_filter()
        self.layoutChanged.emit()

    def notify_file_content_synced(self, node_id: str) -> None:
        if self._catalog is None:
            return
        fresh = self._vfs.get(node_id)
        if fresh is None:
            return
        nodes = list(self._catalog.nodes)
        row_in_all = next((i for i, n in enumerate(nodes) if n.id == node_id), None)
        if row_in_all is None:
            return
        nodes[row_in_all] = fresh
        name_lower = dict(self._catalog.name_lower)
        name_lower[node_id] = fresh.name.lower()
        self._catalog = WorkspaceSearchCatalog(
            tuple(nodes),
            self._catalog.folder_labels,
            name_lower,
        )
        row_in_view = next((j for j, n in enumerate(self._rows) if n.id == node_id), None)
        if row_in_view is None:
            return
        self._rows[row_in_view] = fresh
        top_left = self.index(row_in_view, 0)
        bottom_right = self.index(row_in_view, self.columnCount() - 1)
        self.dataChanged.emit(
            top_left,
            bottom_right,
            [Qt.ItemDataRole.DisplayRole, Qt.ItemDataRole.DecorationRole],
        )

    @staticmethod
    def _row_sort_key(
        node: NodeDTO,
        folder_label: str,
        column: int,
        name_lower: str,
    ) -> tuple:
        if column == 0:
            return (name_lower,)
        if column == 1:
            return (folder_label.lower(), name_lower)
        if column == 2:
            return (_type_label(node).lower(), name_lower)
        if column == 3:
            size = node.size_bytes if node.is_file and node.size_bytes is not None else -1
            return (size, name_lower)
        if column == 4:
            return (node.updated_at, name_lower)
        return (name_lower,)

    def _apply_filter(self) -> None:
        if self._catalog is None:
            self._rows = []
            return
        catalog = self._catalog
        if not self._filter_lower:
            base = list(catalog.nodes)
        else:
            flt = self._filter_lower
            base = [
                n
                for n in catalog.nodes
                if flt in catalog.name_lower.get(n.id, n.name.lower())
            ]
        if self._sort_column is None:
            self._rows = sorted(base, key=lambda n: catalog.name_lower.get(n.id, n.name.lower()))
            return
        reverse = self._sort_order == Qt.SortOrder.DescendingOrder
        col = self._sort_column
        self._rows = sorted(
            base,
            key=lambda n: self._row_sort_key(
                n,
                catalog.folder_labels.get(n.id, ""),
                col,
                catalog.name_lower.get(n.id, n.name.lower()),
            ),
            reverse=reverse,
        )

    def rowCount(self, parent: QModelIndex = QModelIndex()) -> int:  # type: ignore[assignment]
        if parent.isValid():
            return 0
        return len(self._rows)

    def columnCount(self, parent: QModelIndex = QModelIndex()) -> int:  # type: ignore[assignment]
        return 5

    def data(self, index: QModelIndex, role: int = Qt.ItemDataRole.DisplayRole) -> Any:  # type: ignore[assignment]
        if not index.isValid() or self._catalog is None:
            return None
        node = self._rows[index.row()]
        col = index.column()
        if role == Qt.ItemDataRole.DisplayRole:
            if col == 0:
                return node.name
            if col == 1:
                return self._catalog.folder_labels.get(node.id, "")
            if col == 2:
                return _type_label(node)
            if col == 3:
                return _human_size(node.size_bytes) if node.is_file else ""
            if col == 4:
                return _format_local_datetime(node.updated_at)
        if role == Qt.ItemDataRole.DecorationRole and col == 0:
            return self._icons.icon_for_node(
                name=node.name,
                kind=node.kind.value,
                mime_type=node.mime_type,
                extra=dict(node.extra),
            )
        if role == Qt.ItemDataRole.UserRole:
            return node.id
        return None

    def headerData(
        self,
        section: int,
        orientation: Qt.Orientation,
        role: int = Qt.ItemDataRole.DisplayRole,
    ) -> Any:
        if orientation == Qt.Orientation.Horizontal and role == Qt.ItemDataRole.DisplayRole:
            return self.HEADERS[section]
        return None

    def node_at_row(self, row: int) -> NodeDTO | None:
        if 0 <= row < len(self._rows):
            return self._rows[row]
        return None


class WorkspaceFilterTab(FolderBrowseTab):
    """
    在工作空间范围内按名称筛选文件与文件夹。

    继承 :class:`~fx.ui.tabs.folder_browse_tab.FolderBrowseTab` 的表格视图、列排序与右键菜单；
    隐藏面包屑与「上一级」，改用扁平行列表并增加「所在文件夹」列。
    """

    def __init__(
        self,
        vfs: VirtualFsService,
        icons: FileIconRegistry,
        host: QWidget,
        parent: QWidget | None = None,
        *,
        action_registry: ActionRegistry | None = None,
        directory_visibility: DirectoryVisibilityPolicy | None = None,
    ) -> None:
        super().__init__(
            ROOT_NODE_ID,
            vfs,
            icons,
            host,
            parent,
            action_registry=action_registry,
            directory_visibility=directory_visibility,
        )
        self.setObjectName("WorkspaceFilterTab")
        self._up_btn.hide()
        self._crumb_scroll.hide()

        self._search_model = _WorkspaceSearchTableModel(
            vfs,
            icons,
            directory_visibility=directory_visibility,
        )
        self._filter_edit.textChanged.disconnect()
        self._table.setModel(self._search_model)
        self._model = self._search_model
        self._pending_filter_text = ""
        self._filter_debounce = QTimer(self)
        self._filter_debounce.setSingleShot(True)
        self._filter_debounce.setInterval(100)
        self._filter_debounce.timeout.connect(self._apply_debounced_filter)
        self._filter_edit.textChanged.connect(self._on_filter_text_changed)
        self._filter_edit.setPlaceholderText("筛选名称（工作空间内文件与文件夹）…")

        hdr = self._table.horizontalHeader()
        hdr.setSectionResizeMode(0, QHeaderView.ResizeMode.Stretch)
        hdr.setSectionResizeMode(1, QHeaderView.ResizeMode.ResizeToContents)
        for c in (2, 3, 4):
            hdr.setSectionResizeMode(c, QHeaderView.ResizeMode.ResizeToContents)

    def _on_filter_text_changed(self, text: str) -> None:
        self._pending_filter_text = text
        self._filter_debounce.start()

    def _apply_debounced_filter(self) -> None:
        self._search_model.set_name_filter(self._pending_filter_text)

    def set_search_query(self, text: str) -> None:
        """设置筛选关键字并刷新列表。"""
        self._filter_debounce.stop()
        self._pending_filter_text = text
        self._filter_edit.blockSignals(True)
        self._filter_edit.setText(text)
        self._filter_edit.blockSignals(False)
        self._search_model.set_name_filter(text)

    def apply_directory_visibility(self, policy: DirectoryVisibilityPolicy | None) -> None:
        self._visibility = policy
        self._search_model.set_directory_visibility(policy)
        self.refresh_listing()

    def refresh_listing(self) -> None:
        """VFS 变更后重建筛选结果。"""
        self._search_model.reload_workspace()

    def notify_file_content_synced(self, node_id: str) -> None:
        self._search_model.notify_file_content_synced(node_id)

    def _on_row_clicked(self, index: QModelIndex) -> None:
        if not index.isValid():
            return
        mods = QApplication.keyboardModifiers()
        extended_select = bool(
            mods
            & (
                Qt.KeyboardModifier.ControlModifier
                | Qt.KeyboardModifier.ShiftModifier
                | Qt.KeyboardModifier.MetaModifier
            )
        )
        node = self._model.node_at_row(index.row())
        if node is None:
            return
        if extended_select:
            return
        opener = getattr(self._host, "open_tree_node", None)
        if callable(opener):
            opener(node.id)


__all__ = ["WorkspaceFilterTab"]
