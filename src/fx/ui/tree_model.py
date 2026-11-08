""" QAbstractItemModel 包装 VirtualFsService，支持懒加载、树内拖拽移动与 Excel 工作表虚拟子项。

职责划分：行号/子列表/展示元数据缓存在 :mod:`fx.ui.tree_node_cache`，``internalPointer``
载荷对象生命周期在 :mod:`fx.ui.tree_payload_registry`，拖放的 MIME 协议、可放置判定与落点
计算在 :mod:`fx.ui.tree_drag_drop`，增量通知的判定逻辑在 :mod:`fx.ui.tree_structure`；
本模块只做 Qt 模型契约与索引换算。
"""

from __future__ import annotations

from collections.abc import Iterable
from typing import TYPE_CHECKING, Any

from PySide6.QtCore import QAbstractItemModel, QMimeData, QModelIndex, Qt, QTimer

from fx.domain.types import NodeKind
from fx.services.directory_visibility import DirectoryVisibilityPolicy
from fx.services.excel_metadata import is_workbook_filename
from fx.services.virtual_fs import ROOT_NODE_ID, VirtualFsService
from fx.ui.tree_drag_drop import TreeDragDropController
from fx.ui.tree_node_cache import TreeNodeCache, TreeNodeMeta
from fx.ui.tree_payload_registry import (
    ExcelSheetPayload,
    NodeIndexPayload,
    TreePayloadRegistry,
    node_id_of_payload,
)
from fx.ui.tree_structure import TreeStructureNotifier

if TYPE_CHECKING:
    from fx.ui.file_icon_registry import FileIconRegistry


class VfsTreeModel(QAbstractItemModel):
    """
    仅第 0 列；普通节点使用 :class:`NodeIndexPayload`；``.xlsx``/``.xlsm`` 文件下
    挂虚拟子行（各 sheet），由 :class:`ExcelSheetPayload` 表示。

    顶层项为虚拟根 ``root`` 的直接子节点；不在视图中显示根本身。
    结构变更优先使用 insert/remove/move 或 :meth:`notify_folder_children_resync` 按父目录对齐，
    避免 ``beginResetModel`` 以保留展开状态；仅在工作空间切换或无法解析父索引时全量重置。
    """

    def __init__(
        self,
        vfs: VirtualFsService,
        icon_registry: FileIconRegistry | None = None,
        parent: Any = None,
        *,
        directory_visibility: DirectoryVisibilityPolicy | None = None,
    ) -> None:
        super().__init__(parent)
        self._vfs = vfs
        self._root_id = vfs.root_id()
        self._nodes = TreeNodeCache(vfs, directory_visibility)
        self._payloads = TreePayloadRegistry(self)
        self._dnd = TreeDragDropController(self)
        self._notifier = TreeStructureNotifier(self, vfs, self._nodes, self._payloads)
        if icon_registry is None:
            from fx.ui.file_icon_registry import build_default_file_icon_registry

            self._icons = build_default_file_icon_registry()
        else:
            self._icons = icon_registry
        self._workspace_header_caption: str = "名称"

    def vfs(self) -> VirtualFsService:
        return self._vfs

    def root_id(self) -> str:
        return self._root_id

    def node_id_from_index(self, index: QModelIndex) -> str | None:
        """由有效 ``QModelIndex`` 解析 VFS 节点 id；虚拟工作表行返回 ``None``。"""
        if not index.isValid():
            return None
        ptr = index.internalPointer()
        if isinstance(ptr, NodeIndexPayload):
            return ptr.node_id
        return None

    def excel_sheet_from_index(self, index: QModelIndex) -> tuple[str, str] | None:
        """若为 Excel 虚拟工作表行，返回 ``(workbook_node_id, sheet_name)``。"""
        if not index.isValid():
            return None
        ptr = index.internalPointer()
        if isinstance(ptr, ExcelSheetPayload):
            return (ptr.workbook_id, ptr.sheet_name)
        return None

    def metadata_for_node(self, node_id: str) -> TreeNodeMeta | None:
        """行展示元数据；供外部（图标刷新断言、动作层）读取，命中缓存则不回 VFS。"""
        return self._nodes.metadata(node_id)

    def set_directory_visibility(self, policy: DirectoryVisibilityPolicy | None) -> None:
        """更新目录隐藏策略并刷新树结构缓存。"""
        if self._nodes.update_visibility(policy):
            self.invalidate_and_reset()

    def set_vfs(self, vfs: VirtualFsService) -> None:
        """切换工作空间：必须全量重置（数据源替换）。"""
        self.beginResetModel()
        self._payloads.clear()
        self._vfs = vfs
        self._root_id = vfs.root_id()
        self._nodes.use_vfs(vfs)
        self._notifier.use_vfs(vfs)
        self.endResetModel()

    def set_workspace_header_caption(self, caption: str) -> None:
        """
        将水平表头第 0 列标题设为当前工作空间显示名（替换默认「名称」）。

        供主窗口在切换工作空间后同步目录树表头与窗口标题语义。
        """
        cap = (caption or "").strip() or "工作空间"
        if cap == self._workspace_header_caption:
            return
        self._workspace_header_caption = cap
        last = max(0, self.columnCount() - 1)
        self.headerDataChanged.emit(Qt.Orientation.Horizontal, 0, last)

    def invalidate_and_reset(self) -> None:
        """全量重建（仅工作空间切换或无法增量同步时使用）。"""
        self.beginResetModel()
        self._payloads.clear()
        self._nodes.clear()
        self.endResetModel()

    # -- 结构变更通知与索引换算（判定逻辑见 fx.ui.tree_structure） --

    def defer_subtree_payload_drop(self, subtree_ids: frozenset[str]) -> None:
        """
        排到事件队列尾再释放子树索引载荷。

        若在 ``beginRemoveRows`` 与 ``endRemoveRows`` 之间对 ``internalPointer`` 执行
        ``deleteLater()``，部分 Qt 版本在收敛布局时仍可能短暂访问已释放对象导致崩溃。
        """
        QTimer.singleShot(0, lambda r=self._payloads, s=subtree_ids: r.drop_subtree(s))

    def _path_from_root(self, node_id: str) -> list[str]:
        """从虚拟根下到 ``node_id`` 的 id 链（不含 root）。"""
        parts: list[str] = []
        cur: str | None = node_id
        while cur and cur != self._root_id:
            parts.append(cur)
            n = self._vfs.get(cur)
            if n is None or n.parent_id is None:
                return []
            cur = n.parent_id
        parts.reverse()
        return parts

    def index_for_node_id(self, node_id: str) -> QModelIndex:
        """
        按节点 id 解析模型索引，供主窗口做展开/折叠菜单状态判断，也供结构通知定位父行。

        虚拟根返回无效索引（其子节点即顶层行）；路径不完整时同样返回无效索引。
        """
        if node_id == self._root_id:
            return QModelIndex()
        path = self._path_from_root(node_id)
        if not path or path[-1] != node_id:
            return QModelIndex()
        idx = QModelIndex()
        for nid in path:
            pid = self._root_id if not idx.isValid() else node_id_of_payload(idx.internalPointer())
            row = self._nodes.row_of_child(pid, nid)
            if row is None:
                return QModelIndex()
            idx = self.index(row, 0, idx)
        return idx

    def emit_data_changed(self, top_left: QModelIndex, bottom_right: QModelIndex, roles: list[int]) -> None:
        """发出 ``dataChanged``（供 :class:`TreeStructureNotifier` 调用）。"""
        self.dataChanged.emit(top_left, bottom_right, roles)

    def notify_folder_children_resync(self, parent_id: str) -> None:
        """把 ``parent_id`` 的直接子行与 VFS 对齐，见 :meth:`TreeStructureNotifier.resync_children`。"""
        self._notifier.resync_children(parent_id)

    def notify_node_inserted(self, parent_id: str, child_id: str) -> None:
        """VFS 插入子节点后增量插入一行，见 :meth:`TreeStructureNotifier.node_inserted`。"""
        self._notifier.node_inserted(parent_id, child_id)

    def notify_subtree_inserted_bfs(self, start_parent_id: str, root_child_id: str) -> None:
        """导入目录树后自顶向下逐边插入，见 :meth:`TreeStructureNotifier.subtree_inserted_bfs`。"""
        self._notifier.subtree_inserted_bfs(start_parent_id, root_child_id)

    def notify_node_removed(
        self,
        parent_id: str,
        child_id: str,
        row: int,
        subtree_ids: frozenset[str],
    ) -> None:
        """VFS 删除子树后移除一行，见 :meth:`TreeStructureNotifier.node_removed`。"""
        self._notifier.node_removed(parent_id, child_id, row, subtree_ids)

    def notify_node_renamed(self, node_id: str) -> None:
        """节点重命名后刷新显示与图标，见 :meth:`TreeStructureNotifier.node_renamed`。"""
        self._notifier.node_renamed(node_id)

    def notify_workbook_bytes_changed(self, workbook_id: str) -> None:
        """工作簿字节更新后清 sheet 缓存并刷新，见 :meth:`TreeStructureNotifier.workbook_bytes_changed`。"""
        self._notifier.workbook_bytes_changed(workbook_id)

    def notify_file_content_synced(self, node_id: str) -> None:
        """文件内容或 ``extra`` 变更后刷新该行，见 :meth:`TreeStructureNotifier.file_content_synced`。"""
        self._notifier.file_content_synced(node_id)

    def notify_node_moved_cross_parent(
        self,
        old_parent_id: str,
        new_parent_id: str,
        child_id: str,
        old_row: int,
        new_row: int,
        snapshot_old_parent_kids: list[str],
        snapshot_new_parent_kids_before: list[str],
    ) -> None:
        """跨父移动落盘后刷新两父的行，见 :meth:`TreeStructureNotifier.node_moved_cross_parent`。"""
        self._notifier.node_moved_cross_parent(
            old_parent_id,
            new_parent_id,
            child_id,
            old_row,
            new_row,
            snapshot_old_parent_kids,
            snapshot_new_parent_kids_before,
        )

    def _index_under_folder(self, folder_id: str, row: int) -> QModelIndex:
        kids = self._nodes.children_of(folder_id)
        if row < 0 or row >= len(kids):
            return QModelIndex()
        return self.createIndex(row, 0, self._payloads.node_payload(kids[row]))

    def _index_under_workbook(self, workbook_id: str, row: int) -> QModelIndex:
        sheets = self._nodes.sheets_of(workbook_id)
        if row < 0 or row >= len(sheets):
            return QModelIndex()
        return self.createIndex(row, 0, self._payloads.sheet_payload(workbook_id, sheets[row]))

    def index(self, row: int, column: int, parent: QModelIndex = QModelIndex()) -> QModelIndex:  # type: ignore[assignment]
        if column != 0:
            return QModelIndex()
        if not parent.isValid():
            return self._index_under_folder(self._root_id, row)
        ptr = parent.internalPointer()
        if isinstance(ptr, ExcelSheetPayload):
            return QModelIndex()
        if not isinstance(ptr, NodeIndexPayload):
            return QModelIndex()
        nid = ptr.node_id
        meta = self._nodes.metadata(nid)
        if meta is None:
            return QModelIndex()
        if meta.kind == NodeKind.FOLDER.value:
            return self._index_under_folder(nid, row)
        if meta.kind == NodeKind.FILE.value and is_workbook_filename(meta.name):
            return self._index_under_workbook(nid, row)
        return QModelIndex()

    def parent(self, index: QModelIndex) -> QModelIndex:  # type: ignore[override]
        if not index.isValid():
            return QModelIndex()
        ptr = index.internalPointer()
        if isinstance(ptr, ExcelSheetPayload):
            return self.index_for_node_id(ptr.workbook_id)
        if not isinstance(ptr, NodeIndexPayload):
            return QModelIndex()
        nid = ptr.node_id
        meta = self._nodes.metadata(nid)
        if meta is None or meta.parent_id is None:
            return QModelIndex()
        if meta.parent_id == self._root_id:
            return QModelIndex()
        parent_id = meta.parent_id
        pmeta = self._nodes.metadata(parent_id)
        if pmeta is None or pmeta.parent_id is None:
            return QModelIndex()
        grand_id = pmeta.parent_id
        row = self._nodes.row_of_child(grand_id, parent_id)
        if row is None:
            return QModelIndex()
        return self.createIndex(row, 0, self._payloads.node_payload(parent_id))

    def rowCount(self, parent: QModelIndex = QModelIndex()) -> int:  # type: ignore[assignment]
        if parent.column() > 0:
            return 0
        if not parent.isValid():
            return len(self._nodes.children_of(self._root_id))
        ptr = parent.internalPointer()
        if isinstance(ptr, ExcelSheetPayload):
            return 0
        if not isinstance(ptr, NodeIndexPayload):
            return 0
        nid = ptr.node_id
        meta = self._nodes.metadata(nid)
        if meta is None:
            return 0
        if meta.kind == NodeKind.FOLDER.value:
            return len(self._nodes.children_of(nid))
        if meta.kind == NodeKind.FILE.value and is_workbook_filename(meta.name):
            return len(self._nodes.sheets_of(nid))
        return 0

    def hasChildren(self, parent: QModelIndex = QModelIndex()) -> bool:  # type: ignore[override]
        """
        自定义子节点判断，避免 Qt 在「是否显示展开箭头」时对 Excel 工作簿反复 ``rowCount → openpyxl``。

        文件夹用子节点计数缓存/批量预取，**不**为每个子文件夹单独 ``list_children``；
        工作簿在**未展开**前不读 xlsx 字节，展开后再由 ``rowCount`` 懒解析并缓存。
        """
        if parent.column() > 0:
            return False
        if not parent.isValid():
            return len(self._nodes.children_of(self._root_id)) > 0
        ptr = parent.internalPointer()
        if isinstance(ptr, ExcelSheetPayload):
            return False
        if not isinstance(ptr, NodeIndexPayload):
            return False
        nid = ptr.node_id
        meta = self._nodes.metadata(nid)
        if meta is None:
            return False
        if meta.kind == NodeKind.FOLDER.value:
            return self._nodes.has_child_rows(nid)
        if meta.kind == NodeKind.FILE.value and is_workbook_filename(meta.name):
            return True
        return False

    def columnCount(self, parent: QModelIndex = QModelIndex()) -> int:  # type: ignore[assignment]
        return 1

    def data(self, index: QModelIndex, role: int = Qt.ItemDataRole.DisplayRole):  # type: ignore[override]
        if not index.isValid():
            return None
        ptr = index.internalPointer()
        if isinstance(ptr, ExcelSheetPayload):
            if role == Qt.ItemDataRole.DisplayRole:
                return ptr.sheet_name
            if role == Qt.ItemDataRole.DecorationRole:
                return self._icons.icon_for_node(
                    name="sheet.xlsx",
                    kind="file",
                    mime_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
                )
            if role == Qt.ItemDataRole.ToolTipRole:
                return None
            return None
        if not isinstance(ptr, NodeIndexPayload):
            return None
        meta = self._nodes.metadata(ptr.node_id)
        if meta is None:
            return None
        if role == Qt.ItemDataRole.DisplayRole:
            return meta.name
        if role == Qt.ItemDataRole.DecorationRole:
            return self._icons.icon_for_node(
                name=meta.name,
                kind=meta.kind,
                mime_type=meta.mime_type,
                extra=meta.extra,
                allow_system_icon=False,
            )
        if role == Qt.ItemDataRole.ToolTipRole:
            return None
        return None

    def headerData(self, section: int, orientation: Qt.Orientation, role: int = Qt.ItemDataRole.DisplayRole):  # type: ignore[override]
        if orientation == Qt.Orientation.Horizontal and role == Qt.ItemDataRole.DisplayRole and section == 0:
            return self._workspace_header_caption
        return None

    def flags(self, index: QModelIndex) -> Qt.ItemFlag:  # type: ignore[override]
        base = Qt.ItemFlag.ItemIsEnabled | Qt.ItemFlag.ItemIsSelectable
        if not index.isValid():
            return Qt.ItemFlag.ItemIsDropEnabled | base
        ptr = index.internalPointer()
        if isinstance(ptr, ExcelSheetPayload):
            return base
        if not isinstance(ptr, NodeIndexPayload):
            return base
        nid = ptr.node_id
        if nid == ROOT_NODE_ID:
            return base
        if self._vfs.is_recycle_bin_root_folder(nid):
            return base | Qt.ItemFlag.ItemIsDropEnabled
        return base | Qt.ItemFlag.ItemIsDragEnabled | Qt.ItemFlag.ItemIsDropEnabled

    def supportedDragActions(self) -> Qt.DropAction:  # type: ignore[override]
        return Qt.DropAction.MoveAction

    def supportedDropActions(self) -> Qt.DropAction:  # type: ignore[override]
        return Qt.DropAction.MoveAction

    def mimeTypes(self) -> list[str]:  # type: ignore[override]
        return self._dnd.mime_types()

    def mimeData(self, indexes: Iterable[QModelIndex]) -> QMimeData:  # type: ignore[override]
        return self._dnd.mime_data(indexes)

    def canDropMimeData(  # type: ignore[override]
        self,
        data: QMimeData,
        action: Qt.DropAction,
        row: int,
        column: int,
        parent: QModelIndex,
    ) -> bool:
        _ = row, column
        return self._dnd.can_drop(data, action, parent)

    def dropMimeData(  # type: ignore[override]
        self,
        data: QMimeData,
        action: Qt.DropAction,
        row: int,
        column: int,
        parent: QModelIndex,
    ) -> bool:
        return self._dnd.drop(data, action, row, column, parent)

    def apply_remove_then_insert_move(
        self,
        old_parent_id: str,
        new_parent_id: str,
        old_row: int,
        new_row: int,
        snapshot_old_parent_kids: list[str],
        snapshot_new_parent_kids_before: list[str],
        src_id: str,
    ) -> None:
        """用 remove+insert 序列通知移动，见 :meth:`TreeStructureNotifier.remove_then_insert_move`。"""
        self._notifier.remove_then_insert_move(
            old_parent_id,
            new_parent_id,
            old_row,
            new_row,
            snapshot_old_parent_kids,
            snapshot_new_parent_kids_before,
            src_id,
        )

    def resolve_drop_parent(self, parent: QModelIndex) -> str:
        if not parent.isValid():
            return self._root_id
        ptr = parent.internalPointer()
        if isinstance(ptr, ExcelSheetPayload):
            wb = self._vfs.get(ptr.workbook_id)
            if wb is None or wb.parent_id is None:
                return self._root_id
            return wb.parent_id
        if isinstance(ptr, NodeIndexPayload):
            node = self._vfs.get(ptr.node_id)
            if node is None:
                return self._root_id
            if node.is_folder:
                return node.id
            return node.parent_id or self._root_id
        return self._root_id

    def folder_id_for_external_file_drop(self, index: QModelIndex) -> str:
        """
        从系统拖入文件/文件夹时，根据 ``QTreeView.indexAt`` 得到的索引解析目标父文件夹 id。

        语义与行间节点拖放时 :meth:`dropMimeData` 使用的 :meth:`resolve_drop_parent` 一致。
        """
        return self.resolve_drop_parent(index)


__all__ = ["VfsTreeModel"]
