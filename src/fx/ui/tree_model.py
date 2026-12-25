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

from fx.domain.reference_directory import spec_from_extra
from fx.domain.types import NodeKind
from fx.core.vfs.directory_visibility import DirectoryVisibilityPolicy
from fx.core.document.excel.metadata import is_workbook_filename
from fx.core.vfs.service import ROOT_NODE_ID, VirtualFsService
from fx.ui.icons import Icons
from fx.ui.reference_appearance import (
    PROJECTION_TEXT_COLOR,
    PROJECTION_TOOLTIP,
    REFERENCE_FOLDER_COLOR,
    reference_folder_tooltip,
)
from fx.ui.reference_projection import ReferenceProjection
from fx.ui.tree_drag_drop import TreeDragDropController
from fx.ui.tree_node_cache import TreeNodeCache, TreeNodeMeta
from fx.ui.tree_payload_registry import (
    ExcelSheetPayload,
    NodeIndexPayload,
    ReferenceLinkPayload,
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
        self._projection = ReferenceProjection(lambda: self._vfs, self._nodes.filter_nodes)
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

    def reference_link_from_index(self, index: QModelIndex) -> tuple[str, str] | None:
        """若为引用目录投影行，返回 ``(引用目录 id, 真实节点 id)``。"""
        if not index.isValid():
            return None
        ptr = index.internalPointer()
        if isinstance(ptr, ReferenceLinkPayload):
            return (ptr.anchor_id, ptr.target_id)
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
        self._projection.clear()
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
        self._projection.clear()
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
        if self._projection.is_anchor(parent_id):
            self._reload_reference_top(parent_id)
            return
        self._notifier.resync_children(parent_id)
        self._on_reference_folder_changed(parent_id)

    def notify_node_inserted(self, parent_id: str, child_id: str) -> None:
        """VFS 插入子节点后增量插入一行，见 :meth:`TreeStructureNotifier.node_inserted`。"""
        self._projection.note_registry_dirty()
        if self._projection.is_anchor(parent_id):
            return
        self._notifier.node_inserted(parent_id, child_id)
        self._on_reference_folder_changed(parent_id)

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
        self._projection.forget_ids(subtree_ids)
        if self._projection.is_anchor(parent_id):
            return
        self._notifier.node_removed(parent_id, child_id, row, subtree_ids)
        self._on_reference_folder_changed(parent_id)

    def notify_node_renamed(self, node_id: str) -> None:
        """节点重命名后刷新显示与图标，见 :meth:`TreeStructureNotifier.node_renamed`。"""
        self._notifier.node_renamed(node_id)
        renamed = self._vfs.get(node_id)
        if renamed is not None and renamed.parent_id:
            self._on_reference_folder_changed(renamed.parent_id)
        if self._projection.is_anchor(node_id):
            self._reload_reference_top(node_id)
        self._retitle_projection(node_id)

    def notify_workbook_bytes_changed(self, workbook_id: str) -> None:
        """工作簿字节更新后清 sheet 缓存并刷新，见 :meth:`TreeStructureNotifier.workbook_bytes_changed`。"""
        self._notifier.workbook_bytes_changed(workbook_id)
        self._projection.note_registry_dirty()
        self.refresh_references_for_table(workbook_id)

    def notify_file_content_synced(self, node_id: str) -> None:
        """文件内容或 ``extra`` 变更后刷新该行，见 :meth:`TreeStructureNotifier.file_content_synced`。"""
        self._projection.note_registry_dirty()
        self._notifier.file_content_synced(node_id)
        if self._projection.is_anchor(node_id):
            self._reload_reference_top(node_id)
        self.refresh_references_for_table(node_id)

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
        self._on_reference_folder_changed(old_parent_id)
        if new_parent_id != old_parent_id:
            self._on_reference_folder_changed(new_parent_id)

    def refresh_references_for_table(self, table_node_id: str) -> None:
        """表格内容变化后，重算绑定这张表的引用目录。"""
        self._projection.note_registry_dirty()
        for anchor_id in self._projection.anchors_for_table(table_node_id):
            self._reload_reference_top(anchor_id)

    def _on_reference_folder_changed(self, folder_id: str) -> None:
        """源文件夹或投影中的某个真实文件夹变了，刷新对应的只读行。"""
        for anchor_id in self._projection.anchors_for_source(folder_id):
            self._reload_reference_top(anchor_id)
        for anchor_id, target_id in self._projection.nested_targets(folder_id):
            self._reload_reference_nested(anchor_id, target_id)

    def _reload_reference_top(self, anchor_id: str) -> None:
        parent = self.index_for_node_id(anchor_id)
        if not parent.isValid():
            self._projection.invalidate_top(anchor_id)
            return
        old = self._projection.cached_top(anchor_id)
        self._projection.set_top_override(anchor_id, old)
        new = self._projection.preview_top(anchor_id)
        if old == new:
            self._projection.set_top_override(anchor_id, None)
            if new:
                self._emit_span(parent, len(new))
            return
        self._replace_child_rows(parent, old, new, lambda ids: self._projection.set_top_override(anchor_id, ids))

    def _reload_reference_nested(self, anchor_id: str, target_id: str) -> None:
        old = self._projection.peek_nested(anchor_id, target_id)
        if old is None:
            return
        parent = self.index_for_projection(anchor_id, target_id)
        if not parent.isValid():
            self._projection.invalidate_nested(anchor_id, target_id)
            return
        self._projection.set_nested_override(anchor_id, target_id, old)
        new = self._projection.preview_nested(anchor_id, target_id)
        if old == new:
            self._projection.set_nested_override(anchor_id, target_id, None)
            if new:
                self._emit_span(parent, len(new))
            return
        self._replace_child_rows(
            parent,
            old,
            new,
            lambda ids: self._projection.set_nested_override(anchor_id, target_id, ids),
        )

    def _replace_child_rows(
        self,
        parent: QModelIndex,
        old: list[str],
        new: list[str],
        override,
    ) -> None:
        """用 remove + insert 换成新的投影子行。``override`` 在通知期间改 ``rowCount``。"""
        if old:
            self.beginRemoveRows(parent, 0, len(old) - 1)
            override([])
            self.endRemoveRows()
        if new:
            self.beginInsertRows(parent, 0, len(new) - 1)
            override(list(new))
            self.endInsertRows()
        override(None)

    def _emit_span(self, parent: QModelIndex, count: int) -> None:
        if count <= 0:
            return
        top = self.index(0, 0, parent)
        bottom = self.index(count - 1, 0, parent)
        if top.isValid() and bottom.isValid():
            self.dataChanged.emit(
                top,
                bottom,
                [
                    Qt.ItemDataRole.DisplayRole,
                    Qt.ItemDataRole.DecorationRole,
                    Qt.ItemDataRole.ForegroundRole,
                    Qt.ItemDataRole.ToolTipRole,
                ],
            )

    def _retitle_projection(self, node_id: str) -> None:
        roles = [
            Qt.ItemDataRole.DisplayRole,
            Qt.ItemDataRole.DecorationRole,
            Qt.ItemDataRole.ForegroundRole,
            Qt.ItemDataRole.ToolTipRole,
        ]
        for anchor_id, target_id in self._projection.shown_links(node_id):
            index = self.index_for_projection(anchor_id, target_id)
            if index.isValid():
                self.dataChanged.emit(index, index, roles)

    def index_for_projection(self, anchor_id: str, target_id: str, *, _depth: int = 0) -> QModelIndex:
        """投影行的模型索引。直接匹配项挂在引用目录下，更深的项挂在投影父级下。"""
        if _depth > 64:
            return QModelIndex()
        node = self._vfs.get(target_id)
        if node is None:
            return QModelIndex()
        tops = self._projection.top_ids(anchor_id)
        if target_id in tops:
            parent = self.index_for_node_id(anchor_id)
            return self.index(tops.index(target_id), 0, parent)
        if not node.parent_id:
            return QModelIndex()
        parent_index = self.index_for_projection(anchor_id, node.parent_id, _depth=_depth + 1)
        if not parent_index.isValid():
            return QModelIndex()
        siblings = self._projection.nested_ids(anchor_id, node.parent_id)
        if target_id not in siblings:
            return QModelIndex()
        return self.index(siblings.index(target_id), 0, parent_index)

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
        if isinstance(ptr, ReferenceLinkPayload):
            ids = self._projection.nested_ids(ptr.anchor_id, ptr.target_id)
            if row < 0 or row >= len(ids):
                return QModelIndex()
            return self.createIndex(row, 0, self._payloads.link_payload(ptr.anchor_id, ids[row]))
        if not isinstance(ptr, NodeIndexPayload):
            return QModelIndex()
        nid = ptr.node_id
        meta = self._nodes.metadata(nid)
        if meta is None:
            return QModelIndex()
        if meta.kind == NodeKind.FOLDER.value:
            if spec_from_extra(meta.extra) is not None:
                ids = self._projection.top_ids(nid)
                if row < 0 or row >= len(ids):
                    return QModelIndex()
                return self.createIndex(row, 0, self._payloads.link_payload(nid, ids[row]))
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
        if isinstance(ptr, ReferenceLinkPayload):
            tops = self._projection.top_ids(ptr.anchor_id)
            if ptr.target_id in tops:
                return self.index_for_node_id(ptr.anchor_id)
            node = self._vfs.get(ptr.target_id)
            if node is None or not node.parent_id:
                return QModelIndex()
            return self.index_for_projection(ptr.anchor_id, node.parent_id)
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
        if isinstance(ptr, ReferenceLinkPayload):
            return len(self._projection.nested_ids(ptr.anchor_id, ptr.target_id))
        if not isinstance(ptr, NodeIndexPayload):
            return 0
        nid = ptr.node_id
        meta = self._nodes.metadata(nid)
        if meta is None:
            return 0
        if meta.kind == NodeKind.FOLDER.value:
            if spec_from_extra(meta.extra) is not None:
                return len(self._projection.top_ids(nid))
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
        if isinstance(ptr, ReferenceLinkPayload):
            return len(self._projection.nested_ids(ptr.anchor_id, ptr.target_id)) > 0
        if not isinstance(ptr, NodeIndexPayload):
            return False
        nid = ptr.node_id
        meta = self._nodes.metadata(nid)
        if meta is None:
            return False
        if meta.kind == NodeKind.FOLDER.value:
            if spec_from_extra(meta.extra) is not None:
                return len(self._projection.top_ids(nid)) > 0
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
        if isinstance(ptr, ReferenceLinkPayload):
            return self._reference_link_data(ptr, role)
        if not isinstance(ptr, NodeIndexPayload):
            return None
        meta = self._nodes.metadata(ptr.node_id)
        if meta is None:
            return None
        if role == Qt.ItemDataRole.DisplayRole:
            return meta.name
        if role == Qt.ItemDataRole.DecorationRole:
            if spec_from_extra(meta.extra) is not None:
                return Icons.reference_folder()
            return self._icons.icon_for_node(
                name=meta.name,
                kind=meta.kind,
                mime_type=meta.mime_type,
                extra=meta.extra,
                allow_system_icon=False,
            )
        if role == Qt.ItemDataRole.ForegroundRole and spec_from_extra(meta.extra) is not None:
            return REFERENCE_FOLDER_COLOR
        if role == Qt.ItemDataRole.ToolTipRole:
            if spec_from_extra(meta.extra) is not None:
                return reference_folder_tooltip(self._vfs, meta.extra)
            return None
        return None

    def _reference_link_data(self, ptr: ReferenceLinkPayload, role: int):
        """投影行沿用原节点的图标和名称，并用另一颜色标明这是引用。"""
        meta = self._nodes.metadata(ptr.target_id)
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
        if role == Qt.ItemDataRole.ForegroundRole:
            return PROJECTION_TEXT_COLOR
        if role == Qt.ItemDataRole.ToolTipRole:
            return PROJECTION_TOOLTIP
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
        if isinstance(ptr, (ExcelSheetPayload, ReferenceLinkPayload)):
            return base
        if not isinstance(ptr, NodeIndexPayload):
            return base
        nid = ptr.node_id
        if nid == ROOT_NODE_ID:
            return base
        if self._vfs.is_recycle_bin_root_folder(nid):
            return base | Qt.ItemFlag.ItemIsDropEnabled
        node = self._vfs.get(nid)
        if node is not None and spec_from_extra(node.extra) is not None:
            return base | Qt.ItemFlag.ItemIsDragEnabled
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
        if isinstance(ptr, ReferenceLinkPayload):
            return ""
        if isinstance(ptr, ExcelSheetPayload):
            wb = self._vfs.get(ptr.workbook_id)
            if wb is None or wb.parent_id is None:
                return self._root_id
            return wb.parent_id
        if isinstance(ptr, NodeIndexPayload):
            node = self._vfs.get(ptr.node_id)
            if node is None:
                return self._root_id
            if node.is_folder and spec_from_extra(node.extra) is not None:
                return ""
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
