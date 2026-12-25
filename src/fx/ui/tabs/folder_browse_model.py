"""文件夹浏览表格模型：列出某目录直接子项，支持名称筛选、列排序与行图标刷新。

与目录树的 :class:`~fx.ui.tree_model.VfsTreeModel` 列结构与懒加载策略不同，故独立实现；
依赖目录可见性策略过滤隐藏目录。
"""

from __future__ import annotations

from typing import Any

from PySide6.QtCore import QAbstractTableModel, QModelIndex, Qt

from fx.domain.dtos import NodeDTO
from fx.domain.reference_directory import spec_from_extra
from fx.services.directory_visibility import DirectoryVisibilityPolicy
from fx.services.reference_directory import ReferenceDirectoryService
from fx.core.vfs.service import VirtualFsService
from fx.ui.file_icon_registry import FileIconRegistry
from fx.ui.icons import Icons
from fx.ui.node_display import format_local_datetime, human_size, type_label
from fx.ui.reference_appearance import (
    PROJECTION_TEXT_COLOR,
    PROJECTION_TOOLTIP,
    REFERENCE_FOLDER_COLOR,
    reference_folder_tooltip,
)

__all__ = ["FolderTableModel"]


class FolderTableModel(QAbstractTableModel):
    """文件夹直接子项的四列表格（名称/类型/大小/修改时间）。"""

    HEADERS = ["名称", "类型", "大小", "修改时间"]

    def __init__(
        self,
        vfs: VirtualFsService,
        folder_id: str,
        icons: FileIconRegistry,
        *,
        directory_visibility: DirectoryVisibilityPolicy | None = None,
        projection_anchor: str | None = None,
    ) -> None:
        super().__init__()
        self._vfs = vfs
        self._icons = icons
        self._visibility = directory_visibility
        self._projection_anchor = projection_anchor
        self._folder_id = folder_id
        self._filter_lower: str = ""
        self._sort_column: int | None = None
        self._sort_order = Qt.SortOrder.AscendingOrder
        self._all_rows: list[NodeDTO] = []
        self._rows: list[NodeDTO] = []
        self._reload()

    def set_folder_id(self, folder_id: str, *, reset_name_filter: bool = False) -> None:
        """
        切换当前列出的目录并重载子项。

        ``reset_name_filter``：为 True 时清空名称筛选（在浏览路径变化时应为 True，避免沿用
        上级目录的筛选子串）；仅 VFS 刷新且目录未变时应为 False。
        """
        folder_changed = folder_id != self._folder_id
        self.beginResetModel()
        self._folder_id = folder_id
        if reset_name_filter:
            self._filter_lower = ""
        if folder_changed:
            self._sort_column = None
            self._sort_order = Qt.SortOrder.AscendingOrder
        self._reload()
        self.endResetModel()

    def set_name_filter(self, text: str) -> None:
        """按名称子串过滤当前列表（不区分大小写）。"""
        self.beginResetModel()
        self._filter_lower = text.strip().lower()
        self._apply_filter()
        self.endResetModel()

    def clear_column_sort(self) -> None:
        """恢复为未按列排序（与目录树一致的 VFS 子项顺序）。"""
        if self._sort_column is None:
            return
        self.layoutAboutToBeChanged.emit()
        self._sort_column = None
        self._sort_order = Qt.SortOrder.AscendingOrder
        self._apply_filter()
        self.layoutChanged.emit()

    def sort(self, column: int, order: Qt.SortOrder = Qt.SortOrder.AscendingOrder) -> None:
        """表头点击排序；``column < 0`` 时清除列排序。"""
        if column < 0:
            self.clear_column_sort()
            return
        self.layoutAboutToBeChanged.emit()
        self._sort_column = column
        self._sort_order = order
        self._apply_filter()
        self.layoutChanged.emit()

    def set_directory_visibility(self, policy: DirectoryVisibilityPolicy | None) -> None:
        self._visibility = policy

    def notify_file_content_synced(self, node_id: str) -> None:
        """
        节点 ``extra`` 或内容变更后刷新当前列表中的对应行（如图标），不整表 reset。

        仅当 ``node_id`` 为当前文件夹直接子项时生效。
        """
        fresh = self._vfs.get(node_id)
        if fresh is None:
            return
        row_in_all = next((i for i, n in enumerate(self._all_rows) if n.id == node_id), None)
        if row_in_all is None:
            return
        self._all_rows[row_in_all] = fresh
        row_in_view = next((j for j, n in enumerate(self._rows) if n.id == node_id), None)
        if row_in_view is None:
            return
        self._rows[row_in_view] = fresh
        top_left = self.index(row_in_view, 0)
        bottom_right = self.index(row_in_view, self.columnCount() - 1)
        self.dataChanged.emit(
            top_left,
            bottom_right,
            [
                Qt.ItemDataRole.DisplayRole,
                Qt.ItemDataRole.DecorationRole,
            ],
        )

    def _reload(self) -> None:
        anchor = self._projection_anchor
        if anchor:
            rows = ReferenceDirectoryService(self._vfs).listing(anchor, self._folder_id)
            if self._folder_id != anchor and self._visibility is not None:
                rows = self._visibility.filter_nodes(rows, self._vfs)
        else:
            rows = list(self._vfs.list_children_ordered(self._folder_id))
            if self._visibility is not None:
                rows = self._visibility.filter_nodes(rows, self._vfs)
        from fx.features.map.infrastructure.map_annotations.sidecar import visible_nodes

        rows = visible_nodes(rows)
        self._all_rows = rows
        self._apply_filter()

    @staticmethod
    def _row_sort_key(node: NodeDTO, column: int) -> tuple:
        """列排序键；同值时以名称稳定次序。"""
        name_key = node.name.lower()
        if column == 0:
            return (name_key,)
        if column == 1:
            return (type_label(node).lower(), name_key)
        if column == 2:
            size = node.size_bytes if node.is_file and node.size_bytes is not None else -1
            return (size, name_key)
        if column == 3:
            return (node.updated_at, name_key)
        return (name_key,)

    def _apply_filter(self) -> None:
        if not self._filter_lower:
            base = list(self._all_rows)
        else:
            base = [n for n in self._all_rows if self._filter_lower in n.name.lower()]
        if self._sort_column is None:
            self._rows = base
            return
        reverse = self._sort_order == Qt.SortOrder.DescendingOrder
        col = self._sort_column
        self._rows = sorted(base, key=lambda n: self._row_sort_key(n, col), reverse=reverse)

    def rowCount(self, parent: QModelIndex = QModelIndex()) -> int:  # type: ignore[assignment]
        if parent.isValid():
            return 0
        return len(self._rows)

    def columnCount(self, parent: QModelIndex = QModelIndex()) -> int:  # type: ignore[assignment]
        return 4

    def data(self, index: QModelIndex, role: int = Qt.ItemDataRole.DisplayRole) -> Any:  # type: ignore[assignment]
        if not index.isValid():
            return None
        node = self._rows[index.row()]
        col = index.column()
        reference_dir = spec_from_extra(node.extra) is not None
        projected = self._projection_anchor is not None
        if role == Qt.ItemDataRole.ToolTipRole and col == 0:
            if reference_dir:
                return reference_folder_tooltip(self._vfs, dict(node.extra))
            if projected:
                return PROJECTION_TOOLTIP
            return None
        if role == Qt.ItemDataRole.ForegroundRole and col == 0:
            if reference_dir:
                return REFERENCE_FOLDER_COLOR
            if projected:
                return PROJECTION_TEXT_COLOR
            return None
        if role == Qt.ItemDataRole.DisplayRole:
            if col == 0:
                return node.name
            if col == 1:
                if reference_dir:
                    return "引用目录"
                label = type_label(node)
                return f"引用 · {label}" if projected else label
            if col == 2:
                return human_size(node.size_bytes) if node.is_file else ""
            if col == 3:
                return format_local_datetime(node.updated_at)
        if role == Qt.ItemDataRole.DecorationRole and col == 0:
            if reference_dir:
                return Icons.reference_folder()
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

    @property
    def folder_id(self) -> str:
        return self._folder_id

    @property
    def projection_anchor(self) -> str | None:
        """非空时，当前列表是这个引用目录下的只读投影。"""
        return self._projection_anchor
