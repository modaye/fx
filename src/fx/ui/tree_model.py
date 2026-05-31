""" QAbstractItemModel 包装 VirtualFsService，支持懒加载、树内拖拽移动与 Excel 工作表虚拟子项。"""

from __future__ import annotations

from collections import deque
from collections.abc import Iterable
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any

from loguru import logger
from PySide6.QtCore import QAbstractItemModel, QByteArray, QMimeData, QModelIndex, QObject, Qt, QTimer

from fx.domain.dtos import NodeDTO
from fx.domain.types import NodeKind
from fx.services.excel_metadata import is_workbook_filename, is_workbook_node, visible_sheet_names
from fx.services.directory_visibility import DirectoryVisibilityPolicy
from fx.services.virtual_fs import ROOT_NODE_ID, VirtualFsService
from fx.ui.builtin_actions import normalize_delete_targets
from fx.ui.sidebar_tree_debug import sidebar_tree_debug_enabled

if TYPE_CHECKING:
    from fx.ui.file_icon_registry import FileIconRegistry

MIME_NODE_ID = "application/x-fx-node-id"
MIME_NODE_IDS = "application/x-fx-node-ids"


class _NodeIndexPayload(QObject):
    """
    将节点 id 挂在 QObject 上作为 ``internalPointer``，避免原生 str 在 Qt 视图
    拖拽/重绘过程中被 Shiboken 持有野指针而导致崩溃。
    """

    __slots__ = ("node_id",)

    def __init__(self, node_id: str, model: QAbstractItemModel) -> None:
        super().__init__(model)
        self.node_id = node_id


@dataclass(frozen=True, slots=True)
class _TreeNodeMeta:
    """目录树行展示用元数据；在加载父级子列表时一次性写入，避免 ``data``/``hasChildren`` 逐行 ``vfs.get``。"""

    name: str
    kind: str
    mime_type: str | None
    extra: dict[str, Any]
    parent_id: str | None


class _ExcelSheetPayload(QObject):
    """工作簿下虚拟工作表行：非 VFS 节点，指向父工作簿节点 id。"""

    __slots__ = ("workbook_id", "sheet_name")

    def __init__(self, workbook_id: str, sheet_name: str, model: QAbstractItemModel) -> None:
        super().__init__(model)
        self.workbook_id = workbook_id
        self.sheet_name = sheet_name


class VfsTreeModel(QAbstractItemModel):
    """
    仅第 0 列；普通节点使用 :class:`_NodeIndexPayload`；``.xlsx``/``.xlsm`` 文件下
    挂虚拟子行（各 sheet），由 :class:`_ExcelSheetPayload` 表示。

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
        self._visibility = directory_visibility
        self._root_id = vfs.root_id()
        self._cache: dict[str, list[str]] = {}
        self._row_index: dict[str, dict[str, int]] = {}
        self._meta: dict[str, _TreeNodeMeta] = {}
        self._child_count_hint: dict[str, int] = {}
        self._payloads: dict[str, _NodeIndexPayload] = {}
        self._excel_sheet_cache: dict[str, list[str]] = {}
        self._sheet_payloads: dict[tuple[str, str], _ExcelSheetPayload] = {}
        if icon_registry is None:
            from fx.ui.file_icon_registry import build_default_file_icon_registry

            self._icons = build_default_file_icon_registry()
        else:
            self._icons = icon_registry
        self._workspace_header_caption: str = "名称"

    def vfs(self) -> VirtualFsService:
        return self._vfs

    def _ptr_to_id(self, ptr: object | None) -> str:
        if isinstance(ptr, _NodeIndexPayload):
            return ptr.node_id
        msg = f"无效的模型索引载荷: {type(ptr)!r}"
        raise TypeError(msg)

    def node_id_from_index(self, index: QModelIndex) -> str | None:
        """由有效 ``QModelIndex`` 解析 VFS 节点 id；虚拟工作表行返回 ``None``。"""
        if not index.isValid():
            return None
        ptr = index.internalPointer()
        if isinstance(ptr, _ExcelSheetPayload):
            return None
        if isinstance(ptr, _NodeIndexPayload):
            return ptr.node_id
        return None

    def excel_sheet_from_index(self, index: QModelIndex) -> tuple[str, str] | None:
        """若为 Excel 虚拟工作表行，返回 ``(workbook_node_id, sheet_name)``。"""
        if not index.isValid():
            return None
        ptr = index.internalPointer()
        if isinstance(ptr, _ExcelSheetPayload):
            return (ptr.workbook_id, ptr.sheet_name)
        return None

    def _payload_for(self, node_id: str) -> _NodeIndexPayload:
        p = self._payloads.get(node_id)
        if p is None:
            p = _NodeIndexPayload(node_id, self)
            self._payloads[node_id] = p
        return p

    def _sheet_payload(self, workbook_id: str, sheet_name: str) -> _ExcelSheetPayload:
        key = (workbook_id, sheet_name)
        p = self._sheet_payloads.get(key)
        if p is None:
            p = _ExcelSheetPayload(workbook_id, sheet_name, self)
            self._sheet_payloads[key] = p
        return p

    def _clear_index_payloads(self) -> None:
        """在模型结构重置前释放索引载荷对象。"""
        to_drop = list(self._payloads.values())
        self._payloads.clear()
        for p in to_drop:
            p.deleteLater()

    def _clear_sheet_payloads(self) -> None:
        to_drop = list(self._sheet_payloads.values())
        self._sheet_payloads.clear()
        for p in to_drop:
            p.deleteLater()

    def set_directory_visibility(self, policy: DirectoryVisibilityPolicy | None) -> None:
        """更新目录隐藏策略并刷新树结构缓存。"""
        if policy is self._visibility:
            return
        self._visibility = policy
        self.invalidate_and_reset()

    def set_vfs(self, vfs: VirtualFsService) -> None:
        """切换工作空间：必须全量重置（数据源替换）。"""
        self.beginResetModel()
        self._clear_index_payloads()
        self._clear_sheet_payloads()
        self._excel_sheet_cache.clear()
        self._vfs = vfs
        self._root_id = vfs.root_id()
        self._clear_tree_structure_caches()
        self.endResetModel()

    def _filter_nodes_for_ui(self, nodes: list[NodeDTO]) -> list[NodeDTO]:
        if self._visibility is None:
            return nodes
        return self._visibility.filter_nodes(nodes, self._vfs)

    def _clear_tree_structure_caches(self) -> None:
        self._cache.clear()
        self._row_index.clear()
        self._meta.clear()
        self._child_count_hint.clear()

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
        self._clear_index_payloads()
        self._clear_sheet_payloads()
        self._excel_sheet_cache.clear()
        self._clear_tree_structure_caches()
        self.endResetModel()

    # -- 路径与父索引 --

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

    def _parent_qmodel_index(self, parent_id: str) -> QModelIndex:
        """父 id 对应的 ``QModelIndex``；根之下为无效索引。"""
        if parent_id == self._root_id:
            return QModelIndex()
        path = self._path_from_root(parent_id)
        if not path or path[-1] != parent_id:
            return QModelIndex()
        idx = QModelIndex()
        for nid in path:
            pid = self._root_id if not idx.isValid() else self._ptr_to_id(idx.internalPointer())
            row = self._child_row_in_parent(pid, nid)
            if row is None:
                return QModelIndex()
            idx = self.index(row, 0, idx)
        return idx

    def _index_for_node_id(self, node_id: str) -> QModelIndex:
        if node_id == self._root_id:
            return QModelIndex()
        path = self._path_from_root(node_id)
        if not path or path[-1] != node_id:
            return QModelIndex()
        idx = QModelIndex()
        for nid in path:
            pid = self._root_id if not idx.isValid() else self._ptr_to_id(idx.internalPointer())
            row = self._child_row_in_parent(pid, nid)
            if row is None:
                return QModelIndex()
            idx = self.index(row, 0, idx)
        return idx

    def index_for_node_id(self, node_id: str) -> QModelIndex:
        """公开按节点 id 解析模型索引，供主窗口做展开/折叠菜单状态判断。"""
        return self._index_for_node_id(node_id)

    # -- 缓存 --

    @staticmethod
    def _meta_from_dto(node: NodeDTO) -> _TreeNodeMeta:
        return _TreeNodeMeta(
            name=node.name,
            kind=node.kind.value,
            mime_type=node.mime_type,
            extra=dict(node.extra),
            parent_id=node.parent_id,
        )

    def _meta_for(self, node_id: str) -> _TreeNodeMeta | None:
        hit = self._meta.get(node_id)
        if hit is not None:
            return hit
        node = self._vfs.get(node_id)
        if node is None:
            return None
        hit = self._meta_from_dto(node)
        self._meta[node_id] = hit
        return hit

    def _child_row_in_parent(self, parent_id: str, child_id: str) -> int | None:
        by_id = self._row_index.get(parent_id)
        if by_id is not None:
            row = by_id.get(child_id)
            if row is not None:
                return row
        kids = self._folder_child_vfs_ids(parent_id)
        by_id = self._row_index.get(parent_id)
        if by_id is None:
            return None
        return by_id.get(child_id)

    def _assign_parent_children_ids(self, parent_id: str, kids: list[str]) -> None:
        self._cache[parent_id] = kids
        self._row_index[parent_id] = {nid: i for i, nid in enumerate(kids)}

    def _apply_loaded_children(
        self,
        parent_id: str,
        nodes: list[NodeDTO],
    ) -> list[str]:
        nodes = self._filter_nodes_for_ui(nodes)
        kids = [n.id for n in nodes]
        self._assign_parent_children_ids(parent_id, kids)
        folder_ids: list[str] = []
        for n in nodes:
            self._meta[n.id] = self._meta_from_dto(n)
            if n.is_folder:
                folder_ids.append(n.id)
        if folder_ids:
            if self._visibility is not None and not self._visibility.show_all:
                for fid in folder_ids:
                    sub = self._filter_nodes_for_ui(self._vfs.list_children_ordered(fid))
                    self._child_count_hint[fid] = len(sub)
            else:
                counts = self._vfs.child_counts_for_parents(folder_ids)
                for fid in folder_ids:
                    self._child_count_hint[fid] = counts.get(fid, 0)
        return kids

    def _folder_child_vfs_ids(self, parent_id: str) -> list[str]:
        """某父节点在 VFS 中的真实子节点 id 列表（不含 Excel 虚拟 sheet）。"""
        cached = self._cache.get(parent_id)
        if cached is not None:
            return cached
        nodes = self._vfs.list_children_ordered(parent_id)
        return self._apply_loaded_children(parent_id, nodes)

    def _sync_cache_for_parent(self, parent_id: str) -> list[str]:
        nodes = self._vfs.list_children_ordered(parent_id)
        return self._apply_loaded_children(parent_id, nodes)

    def _folder_has_child_rows(self, folder_id: str) -> bool:
        cached = self._cache.get(folder_id)
        if cached is not None:
            return len(cached) > 0
        if self._visibility is not None and not self._visibility.show_all:
            visible = self._filter_nodes_for_ui(self._vfs.list_children_ordered(folder_id))
            self._child_count_hint[folder_id] = len(visible)
            return len(visible) > 0
        hint = self._child_count_hint.get(folder_id)
        if hint is not None:
            return hint > 0
        has = self._vfs.folder_has_children(folder_id)
        self._child_count_hint[folder_id] = 1 if has else 0
        return has

    def _excel_visible_sheet_rows(self, workbook_id: str) -> list[str]:
        if workbook_id in self._excel_sheet_cache:
            return self._excel_sheet_cache[workbook_id]
        node = self._vfs.get(workbook_id)
        if node is None or not is_workbook_node(node):
            self._excel_sheet_cache[workbook_id] = []
            return []
        try:
            data = self._vfs.read_file_bytes(workbook_id)
            names = visible_sheet_names(node, data)
        except Exception:
            names = []
        self._excel_sheet_cache[workbook_id] = names
        return names

    def _purge_subtree_cache_keys_only(self, subtree_ids: frozenset[str]) -> None:
        """从子列表缓存中移除子树各节点，避免已删父 id 仍命中旧缓存。"""
        for nid in subtree_ids:
            self._cache.pop(nid, None)
            self._row_index.pop(nid, None)
            self._meta.pop(nid, None)
            self._child_count_hint.pop(nid, None)
            self._excel_sheet_cache.pop(nid, None)

    def _cached_subtree_ids(self, root_id: str) -> frozenset[str]:
        """根据当前模型缓存收集旧子树 id，用于 VFS 已删除后仍能完整清理索引载荷。"""
        out: set[str] = set()
        dq: deque[str] = deque([root_id])
        while dq:
            nid = dq.popleft()
            if nid in out:
                continue
            out.add(nid)
            dq.extend(self._cache.get(nid, []))
        return frozenset(out)

    def _detach_subtree_payloads_after_structure_change(self, subtree_ids: frozenset[str]) -> None:
        """
        在 ``endRemoveRows`` / ``endResetModel`` 之后释放子树索引载荷。

        若在 ``beginRemoveRows`` 与 ``endRemoveRows`` 之间对 ``internalPointer`` 执行
        ``deleteLater()``，部分 Qt 版本在收敛布局时仍可能短暂访问已释放对象导致崩溃。
        """
        logger.debug(
            "detach subtree payloads: {} node(s), {} sheet payload key(s)",
            len(subtree_ids),
            sum(1 for k in self._sheet_payloads if k[0] in subtree_ids),
        )
        for nid in subtree_ids:
            p = self._payloads.pop(nid, None)
            if p is not None:
                p.deleteLater()
        rm_keys = [k for k in self._sheet_payloads if k[0] in subtree_ids]
        for k in rm_keys:
            sp = self._sheet_payloads.pop(k, None)
            if sp is not None:
                sp.deleteLater()

    def _purge_subtree_cache_and_payloads(self, subtree_ids: frozenset[str]) -> None:
        """兼容旧调用路径：同步清缓存并延迟释放载荷（若有）。"""
        self._purge_subtree_cache_keys_only(subtree_ids)
        self._detach_subtree_payloads_after_structure_change(subtree_ids)

    # -- 增量通知（供 MainWindow / 动作调用） --

    def _purge_metadata_after_child_disappeared_from_parent(self, node_id: str) -> None:
        """
        某节点不再出现在其父下列表后，清理懒加载缓存与（若已删）子树索引载荷。

        若节点仍在 VFS 中（如已移到其他父目录），仅清该节点子列表缓存，保留 ``_payload_for``。
        """
        if self._vfs.get(node_id) is None:
            try:
                st = frozenset(self._vfs.subtree_node_ids(node_id))
            except Exception:  # noqa: BLE001
                st = frozenset([node_id])
            self._purge_subtree_cache_keys_only(st)
            QTimer.singleShot(0, lambda m=self, s=st: m._detach_subtree_payloads_after_structure_change(s))
        else:
            self._cache.pop(node_id, None)
            self._row_index.pop(node_id, None)
            self._meta.pop(node_id, None)
            self._child_count_hint.pop(node_id, None)
            self._excel_sheet_cache.pop(node_id, None)

    def notify_folder_children_resync(self, parent_id: str) -> None:
        """
        将 ``parent_id`` 下**直接子节点**行与 VFS 当前列表对齐（整块 remove+insert），不 ``beginResetModel``。

        用于缓存与磁盘状态不一致、或无法安全单行 insert/remove 时的回退，语义类似 QFileSystemModel
        对单目录的刷新。
        """
        pq = QModelIndex() if parent_id == self._root_id else self._parent_qmodel_index(parent_id)
        if parent_id != self._root_id and not pq.isValid():
            self.invalidate_and_reset()
            return

        new_kids = [n.id for n in self._vfs.list_children_ordered(parent_id)]

        old_kids = self._cache.get(parent_id)
        if old_kids == new_kids:
            return

        old_n = len(old_kids) if old_kids else 0
        new_n = len(new_kids)

        if old_kids is None:
            nodes = self._vfs.list_children_ordered(parent_id)
            self._apply_loaded_children(parent_id, nodes)
            for nid in new_kids:
                self._payload_for(nid)
            if new_n > 0:
                self.beginInsertRows(pq, 0, new_n - 1)
                self.endInsertRows()
            return

        removed_subtrees = [
            self._cached_subtree_ids(x)
            for x in old_kids
            if x not in new_kids
        ]

        if old_n > 0:
            self.beginRemoveRows(pq, 0, old_n - 1)
            self._cache.pop(parent_id, None)
            self._row_index.pop(parent_id, None)
            self.endRemoveRows()

        for st in removed_subtrees:
            self._purge_subtree_cache_keys_only(st)
            QTimer.singleShot(0, lambda m=self, s=st: m._detach_subtree_payloads_after_structure_change(s))

        nodes = self._vfs.list_children_ordered(parent_id)
        self._apply_loaded_children(parent_id, nodes)
        for nid in new_kids:
            self._payload_for(nid)
        if new_n > 0:
            self.beginInsertRows(pq, 0, new_n - 1)
            self.endInsertRows()

    def notify_node_inserted(self, parent_id: str, child_id: str) -> None:
        """在 VFS 已插入子节点后调用；若父级子列表尚未缓存则仅更新缓存（不 emit）。"""
        kids_after = [n.id for n in self._vfs.list_children(parent_id)]
        if child_id not in kids_after:
            return
        row = kids_after.index(child_id)
        pq = self._parent_qmodel_index(parent_id)
        old = self._cache.get(parent_id)
        expected_before = kids_after[:row] + kids_after[row + 1 :]
        if old is None:
            nodes = self._vfs.list_children_ordered(parent_id)
            self._apply_loaded_children(parent_id, nodes)
            self._payload_for(child_id)
            return
        if old != expected_before:
            self.notify_folder_children_resync(parent_id)
            return
        self.beginInsertRows(pq, row, row)
        self._assign_parent_children_ids(parent_id, kids_after)
        node = self._vfs.get(child_id)
        if node is not None:
            self._meta[child_id] = self._meta_from_dto(node)
            if node.is_folder:
                self._child_count_hint.pop(child_id, None)
        self._payload_for(child_id)
        self.endInsertRows()

    def notify_subtree_inserted_bfs(self, start_parent_id: str, root_child_id: str) -> None:
        """导入目录树后自顶向下逐边插入，保留现有展开状态。"""
        dq: deque[tuple[str, str]] = deque([(start_parent_id, root_child_id)])
        while dq:
            p_nid, c_nid = dq.popleft()
            self.notify_node_inserted(p_nid, c_nid)
            node = self._vfs.get(c_nid)
            if node is None or not node.is_folder:
                continue
            for ch in self._vfs.list_children(c_nid):
                dq.append((c_nid, ch.id))

    def notify_node_removed(self, parent_id: str, child_id: str, row: int, subtree_ids: frozenset[str]) -> None:
        """
        在 VFS 已删除子树后调用。

        说明：
            早期实现尝试对单节点删除走 ``beginRemoveRows`` / ``endRemoveRows`` 增量路径，
            以保留展开状态；删除后 VFS 已不再包含目标节点，因此这里必须完全依赖删除前
            的 ``row`` 与当前父级缓存做切片。与其它结构同步不同，单节点删除不主动释放
            已删行的 ``internalPointer`` 载荷，避免 Qt 在 ``endRemoveRows`` 之后短时间内
            仍访问旧索引对象时命中已释放 QObject 而崩溃；这些载荷会在后续整表 reset /
            工作空间切换时统一回收。

        Args:
            parent_id: 被删节点的直接父 id。
            child_id: 被删根节点 id。
            row: 删除前该节点在父级子列表中的行号（0-based）；若父从未缓存子列表可忽略一致性校验。
            subtree_ids: 删除**前** :meth:`VirtualFsService.subtree_node_ids` 的结果。
        """
        pq = self._parent_qmodel_index(parent_id)
        if parent_id != self._root_id and not pq.isValid():
            logger.warning(
                "notify_node_removed: 无法解析父索引 parent_id={} child_id={}，执行 invalidate_and_reset",
                parent_id,
                child_id,
            )
            self.invalidate_and_reset()
            return

        kids_before = self._cache.get(parent_id)
        if kids_before is None:
            logger.debug(
                "notify_node_removed: parent cache miss parent_id={} child_id={}，仅清理元数据",
                parent_id,
                child_id,
            )
            self._purge_subtree_cache_keys_only(subtree_ids)
            return
        if row < 0 or row >= len(kids_before) or kids_before[row] != child_id:
            logger.warning(
                "notify_node_removed: cache 与删除参数不一致 parent_id={} row={} child_id={} "
                "cache_len={} cache_at_row={}，执行 invalidate_and_reset",
                parent_id,
                row,
                child_id,
                len(kids_before),
                kids_before[row] if 0 <= row < len(kids_before) else None,
            )
            self.invalidate_and_reset()
            return

        expected_after = kids_before[:row] + kids_before[row + 1 :]
        vfs_after = [n.id for n in self._vfs.list_children_ordered(parent_id)]
        if expected_after != vfs_after:
            logger.warning(
                "notify_node_removed: 切片子列表与 VFS 不一致 parent_id={} expected={} vfs={}，执行 invalidate_and_reset",
                parent_id,
                expected_after,
                vfs_after,
            )
            self.invalidate_and_reset()
            return

        logger.debug(
            "notify_node_removed: removeRows parent_id={} row={} child_id={} subtree_size={}",
            parent_id,
            row,
            child_id,
            len(subtree_ids),
        )
        self.beginRemoveRows(pq, row, row)
        self._assign_parent_children_ids(parent_id, expected_after)
        self._purge_subtree_cache_keys_only(subtree_ids)
        self.endRemoveRows()

    def notify_node_renamed(self, node_id: str) -> None:
        """节点重命名后刷新显示与图标（扩展名/MIME 可能变）。"""
        self._meta.pop(node_id, None)
        self._excel_sheet_cache.pop(node_id, None)
        rm_keys = [k for k in self._sheet_payloads if k[0] == node_id]
        for k in rm_keys:
            sp = self._sheet_payloads.pop(k, None)
            if sp is not None:
                sp.deleteLater()
        idx = self._index_for_node_id(node_id)
        if not idx.isValid():
            return
        roles = [
            Qt.ItemDataRole.DisplayRole,
            Qt.ItemDataRole.DecorationRole,
            Qt.ItemDataRole.ToolTipRole,
        ]
        self.dataChanged.emit(idx, idx, roles)

    def notify_workbook_bytes_changed(self, workbook_id: str) -> None:
        """工作簿文件字节更新后清除 sheet 缓存（如外部同步后刷新子行列表）。"""
        self._excel_sheet_cache.pop(workbook_id, None)
        pq = self._index_for_node_id(workbook_id)
        if pq.isValid():
            n = len(self._excel_visible_sheet_rows(workbook_id))
            self.dataChanged.emit(pq, pq, [Qt.ItemDataRole.DisplayRole])
            if n > 0:
                tl = self.index(0, 0, pq)
                br = self.index(n - 1, 0, pq)
                self.dataChanged.emit(tl, br, [Qt.ItemDataRole.DisplayRole])

    def notify_file_content_synced(self, node_id: str) -> None:
        """
        虚拟文件内容或 ``extra`` 元数据变更后更新视图；不重建整棵树。

        须先丢弃 ``_meta`` 中该节点的缓存，否则 ``DecorationRole``（如 Word 校验红标）
        仍会使用旧的 ``extra``。Excel 工作簿另清 sheet 懒加载缓存。
        """
        self._meta.pop(node_id, None)
        node = self._vfs.get(node_id)
        if node is None:
            return
        if is_workbook_node(node):
            self.notify_workbook_bytes_changed(node_id)
            return
        idx = self._index_for_node_id(node_id)
        if idx.isValid():
            self.dataChanged.emit(
                idx,
                idx,
                [
                    Qt.ItemDataRole.DisplayRole,
                    Qt.ItemDataRole.ToolTipRole,
                    Qt.ItemDataRole.DecorationRole,
                ],
            )

    def _index_under_folder(self, folder_id: str, row: int) -> QModelIndex:
        kids = self._folder_child_vfs_ids(folder_id)
        if row < 0 or row >= len(kids):
            return QModelIndex()
        return self.createIndex(row, 0, self._payload_for(kids[row]))

    def _index_under_workbook(self, workbook_id: str, row: int) -> QModelIndex:
        sheets = self._excel_visible_sheet_rows(workbook_id)
        if row < 0 or row >= len(sheets):
            return QModelIndex()
        return self.createIndex(row, 0, self._sheet_payload(workbook_id, sheets[row]))

    def index(self, row: int, column: int, parent: QModelIndex = QModelIndex()) -> QModelIndex:  # type: ignore[assignment]
        if column != 0:
            return QModelIndex()
        if not parent.isValid():
            return self._index_under_folder(self._root_id, row)
        ptr = parent.internalPointer()
        if isinstance(ptr, _ExcelSheetPayload):
            return QModelIndex()
        if not isinstance(ptr, _NodeIndexPayload):
            return QModelIndex()
        nid = ptr.node_id
        meta = self._meta_for(nid)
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
        if isinstance(ptr, _ExcelSheetPayload):
            return self._index_for_node_id(ptr.workbook_id)
        if not isinstance(ptr, _NodeIndexPayload):
            return QModelIndex()
        nid = ptr.node_id
        meta = self._meta_for(nid)
        if meta is None or meta.parent_id is None:
            return QModelIndex()
        if meta.parent_id == self._root_id:
            return QModelIndex()
        parent_id = meta.parent_id
        pmeta = self._meta_for(parent_id)
        if pmeta is None or pmeta.parent_id is None:
            return QModelIndex()
        grand_id = pmeta.parent_id
        row = self._child_row_in_parent(grand_id, parent_id)
        if row is None:
            return QModelIndex()
        return self.createIndex(row, 0, self._payload_for(parent_id))

    def rowCount(self, parent: QModelIndex = QModelIndex()) -> int:  # type: ignore[assignment]
        if parent.column() > 0:
            return 0
        if not parent.isValid():
            return len(self._folder_child_vfs_ids(self._root_id))
        ptr = parent.internalPointer()
        if isinstance(ptr, _ExcelSheetPayload):
            return 0
        if not isinstance(ptr, _NodeIndexPayload):
            return 0
        nid = ptr.node_id
        meta = self._meta_for(nid)
        if meta is None:
            return 0
        if meta.kind == NodeKind.FOLDER.value:
            return len(self._folder_child_vfs_ids(nid))
        if meta.kind == NodeKind.FILE.value and is_workbook_filename(meta.name):
            return len(self._excel_visible_sheet_rows(nid))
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
            return len(self._folder_child_vfs_ids(self._root_id)) > 0
        ptr = parent.internalPointer()
        if isinstance(ptr, _ExcelSheetPayload):
            return False
        if not isinstance(ptr, _NodeIndexPayload):
            return False
        nid = ptr.node_id
        meta = self._meta_for(nid)
        if meta is None:
            return False
        if meta.kind == NodeKind.FOLDER.value:
            return self._folder_has_child_rows(nid)
        if meta.kind == NodeKind.FILE.value and is_workbook_filename(meta.name):
            return True
        return False

    def columnCount(self, parent: QModelIndex = QModelIndex()) -> int:  # type: ignore[assignment]
        return 1

    def data(self, index: QModelIndex, role: int = Qt.ItemDataRole.DisplayRole):  # type: ignore[override]
        if not index.isValid():
            return None
        ptr = index.internalPointer()
        if isinstance(ptr, _ExcelSheetPayload):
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
        if not isinstance(ptr, _NodeIndexPayload):
            return None
        meta = self._meta_for(ptr.node_id)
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
        if isinstance(ptr, _ExcelSheetPayload):
            return base
        if not isinstance(ptr, _NodeIndexPayload):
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
        return [MIME_NODE_IDS, MIME_NODE_ID]

    def mimeData(self, indexes: Iterable[QModelIndex]) -> QMimeData:  # type: ignore[override]
        """将当前选中的多个树节点 id 写入 MIME（UTF-8 每行一个 id），并保留首项兼容旧格式。"""
        md = QMimeData()
        ordered: list[str] = []
        seen: set[str] = set()
        for idx in indexes:
            if not idx.isValid() or idx.column() != 0:
                continue
            nid = self.node_id_from_index(idx)
            if nid is None or nid in seen:
                continue
            if self._vfs.is_recycle_bin_root_folder(nid):
                continue
            seen.add(nid)
            ordered.append(nid)
        if not ordered:
            return md
        if sidebar_tree_debug_enabled():
            logger.debug("VfsTreeModel.mimeData n_indexes={} node_ids={}", len(ordered), ordered[:12])
        payload = "\n".join(ordered).encode("utf-8")
        md.setData(MIME_NODE_IDS, QByteArray(payload))
        md.setData(MIME_NODE_ID, QByteArray(ordered[0].encode("utf-8")))
        return md

    @staticmethod
    def _parse_drag_source_ids_from_mime(data: QMimeData) -> list[str]:
        if data.hasFormat(MIME_NODE_IDS):
            raw = bytes(data.data(MIME_NODE_IDS)).decode("utf-8").strip()
            if raw:
                return [ln.strip() for ln in raw.splitlines() if ln.strip()]
        if data.hasFormat(MIME_NODE_ID):
            one = bytes(data.data(MIME_NODE_ID)).decode("utf-8").strip()
            return [one] if one else []
        return []

    def _normalized_drag_targets(self, data: QMimeData) -> list[str] | None:
        """解析拖放 MIME，剔除根与系统回收站，并按父子关系归并（与删除/软删一致）。"""
        raw_ids = self._parse_drag_source_ids_from_mime(data)
        if not raw_ids:
            return None
        nodes: list[NodeDTO] = []
        seen: set[str] = set()
        for nid in raw_ids:
            if nid in seen:
                continue
            seen.add(nid)
            node = self._vfs.get(nid)
            if node is None or node.parent_id is None:
                continue
            if nid == ROOT_NODE_ID or self._vfs.is_recycle_bin_root_folder(nid):
                continue
            nodes.append(node)
        if not nodes:
            return None
        norm = normalize_delete_targets(self._vfs, nodes)
        out = [n.id for n in norm]
        return out or None

    def _is_target_under_any_moved_node(self, moved_ids: set[str], target_parent_id: str) -> bool:
        cur: str | None = target_parent_id
        seen = 0
        while cur is not None and seen < 65536:
            if cur in moved_ids:
                return True
            n = self._vfs.get(cur)
            if n is None:
                break
            cur = n.parent_id
            seen += 1
        return False

    def canDropMimeData(  # type: ignore[override]
        self,
        data: QMimeData,
        action: Qt.DropAction,
        row: int,
        column: int,
        parent: QModelIndex,
    ) -> bool:
        if action != Qt.DropAction.MoveAction:
            return False
        if not (data.hasFormat(MIME_NODE_IDS) or data.hasFormat(MIME_NODE_ID)):
            return False
        norm_ids = self._normalized_drag_targets(data)
        if not norm_ids:
            return False
        target_parent_id = self._resolve_drop_parent(parent)
        if self._vfs.get(target_parent_id) is None:
            return False
        moved = set(norm_ids)
        if target_parent_id in moved:
            return False
        if self._is_target_under_any_moved_node(moved, target_parent_id):
            return False
        if len(norm_ids) > 1:
            parents = {self._vfs.get(nid).parent_id for nid in norm_ids}
            if None in parents or len(parents) != 1:
                return False
        return True

    def _qt_drop_insert_pos_same_parent(self, row: int, old_idx: int, dest_without_src: list[str]) -> int:
        """同源拖动：``dest_without_src`` 为去掉拖动项后的子 id 列表；``row`` 为 Qt 在完整子行数下的插入行。"""
        m = len(dest_without_src)
        full = m + 1
        if row < 0 or row > full:
            return m
        insert_at = min(max(0, row), full)
        if old_idx < insert_at:
            insert_at -= 1
        return max(0, min(insert_at, m))

    @staticmethod
    def _qt_drop_insert_pos_cross_parent(row: int, dest_before: list[str]) -> int:
        """跨文件夹：``dest_before`` 为移动前目标目录子节点（不含拖入项）。"""
        m = len(dest_before)
        if row < 0 or row > m:
            return m
        return min(max(0, row), m)

    def _qt_drop_insert_pos_same_parent_multi(
        self, row: int, old_kids: list[str], block_ordered: list[str]
    ) -> tuple[int, list[str]]:
        """同源多选：返回在去掉块后的子列表中的插入位置。"""
        blk = frozenset(block_ordered)
        dest_wo = [x for x in old_kids if x not in blk]
        m = len(dest_wo)
        k = len(block_ordered)
        full = m + k
        if row < 0 or row > full:
            insert_at = m
        else:
            insert_at = min(max(0, row), full)
            old_min = min(old_kids.index(x) for x in block_ordered)
            if old_min < insert_at:
                insert_at -= k
            insert_at = max(0, min(insert_at, m))
        return insert_at, dest_wo

    def _drop_single_internal_node(
        self,
        src_id: str,
        row: int,
        parent: QModelIndex,
        target_parent_id: str,
    ) -> bool:
        """单节点树内拖放（保持原有增量 ``beginRemoveRows``/``beginInsertRows`` 路径）。"""
        _ = parent
        node = self._vfs.get(src_id)
        if node is None or node.parent_id is None:
            return False
        old_parent_id = node.parent_id
        old_kids = [n.id for n in self._vfs.list_children(old_parent_id)]
        try:
            old_row = old_kids.index(src_id)
        except ValueError:
            return False

        if target_parent_id == src_id or self._vfs.get(target_parent_id) is None:
            return False
        if self._is_target_under_any_moved_node({src_id}, target_parent_id):
            return False

        pre_target = [n.id for n in self._vfs.list_children(target_parent_id)]
        snap_old = list(old_kids)
        snap_target_before = list(pre_target)

        same_parent = old_parent_id == target_parent_id
        try:
            if same_parent:
                dest_wo = [x for x in old_kids if x != src_id]
                insert_at = self._qt_drop_insert_pos_same_parent(row, old_row, dest_wo)
                reordered = dest_wo[:insert_at] + [src_id] + dest_wo[insert_at:]
                self._vfs.reorder_within_parent(target_parent_id, reordered)
            else:
                self._vfs.move(src_id, target_parent_id)
                insert_at = self._qt_drop_insert_pos_cross_parent(row, list(pre_target))
                kids_no = list(pre_target)
                insert_at = max(0, min(insert_at, len(kids_no)))
                reordered = kids_no[:insert_at] + [src_id] + kids_no[insert_at:]
                self._vfs.reorder_within_parent(target_parent_id, reordered)
        except Exception:
            return False

        final_new = [n.id for n in self._vfs.list_children(target_parent_id)]
        try:
            new_row = final_new.index(src_id)
        except ValueError:
            self.notify_folder_children_resync(old_parent_id)
            self.notify_folder_children_resync(target_parent_id)
            return True

        def _apply() -> None:
            self._apply_drag_drop_remove_then_insert(
                old_parent_id,
                target_parent_id,
                old_row,
                new_row,
                snap_old,
                snap_target_before,
                src_id,
            )

        QTimer.singleShot(0, _apply)
        return True

    def _drop_multiple_internal_nodes(self, norm_ids: list[str], row: int, target_parent_id: str) -> bool:
        """多选且同源父节点时的树内拖放；落盘后仅同步源/目标父目录子列表。"""
        n0 = self._vfs.get(norm_ids[0])
        if n0 is None or n0.parent_id is None:
            return False
        old_parent_id = n0.parent_id
        same_parent = old_parent_id == target_parent_id
        old_kids = [n.id for n in self._vfs.list_children(old_parent_id)]
        blk = set(norm_ids)
        block_ordered = [x for x in old_kids if x in blk]
        if len(block_ordered) != len(norm_ids):
            return False

        pre_target = [n.id for n in self._vfs.list_children(target_parent_id)]
        try:
            if same_parent:
                insert_at, dest_wo = self._qt_drop_insert_pos_same_parent_multi(row, old_kids, block_ordered)
                reordered = dest_wo[:insert_at] + block_ordered + dest_wo[insert_at:]
                self._vfs.reorder_within_parent(target_parent_id, reordered)
            else:
                insert_at = self._qt_drop_insert_pos_cross_parent(row, list(pre_target))
                kids_no = list(pre_target)
                insert_at = max(0, min(insert_at, len(kids_no)))
                desired = kids_no[:insert_at] + block_ordered + kids_no[insert_at:]
                for sid in block_ordered:
                    self._vfs.move(sid, target_parent_id)
                self._vfs.reorder_within_parent(target_parent_id, desired)
        except Exception:
            return False

        def _apply() -> None:
            self.notify_folder_children_resync(old_parent_id)
            self.notify_folder_children_resync(target_parent_id)

        QTimer.singleShot(0, _apply)
        return True

    def dropMimeData(  # type: ignore[override]
        self,
        data: QMimeData,
        action: Qt.DropAction,
        row: int,
        column: int,
        parent: QModelIndex,
    ) -> bool:
        if action != Qt.DropAction.MoveAction:
            return False
        if not (data.hasFormat(MIME_NODE_IDS) or data.hasFormat(MIME_NODE_ID)):
            return False
        norm_ids = self._normalized_drag_targets(data)
        if not norm_ids:
            return False
        target_parent_id = self._resolve_drop_parent(parent)
        if sidebar_tree_debug_enabled():
            logger.debug(
                "VfsTreeModel.dropMimeData row={} col={} parent_valid={} n_targets={} target_parent={}",
                row,
                column,
                parent.isValid(),
                len(norm_ids),
                target_parent_id,
            )
        if self._vfs.get(target_parent_id) is None:
            return False
        moved = set(norm_ids)
        if target_parent_id in moved:
            return False
        if self._is_target_under_any_moved_node(moved, target_parent_id):
            return False
        if len(norm_ids) > 1:
            parents = {self._vfs.get(nid).parent_id for nid in norm_ids}
            if None in parents or len(parents) != 1:
                return False

        if len(norm_ids) == 1:
            return self._drop_single_internal_node(norm_ids[0], row, parent, target_parent_id)
        return self._drop_multiple_internal_nodes(norm_ids, row, target_parent_id)

    def _apply_drag_drop_remove_then_insert(
        self,
        old_parent_id: str,
        new_parent_id: str,
        old_row: int,
        new_row: int,
        snapshot_old_parent_kids: list[str],
        snapshot_new_parent_kids_before: list[str],
        src_id: str,
    ) -> None:
        """
        用 ``beginRemoveRows`` + ``beginInsertRows`` 通知变更，避免 ``beginMoveRows``/``endMoveRows``
        与 Qt 坐标系不一致导致的 ``Invalid index``。
        """
        self._assign_parent_children_ids(old_parent_id, list(snapshot_old_parent_kids))
        if new_parent_id != old_parent_id:
            self._assign_parent_children_ids(new_parent_id, list(snapshot_new_parent_kids_before))

        old_pq = self._parent_qmodel_index(old_parent_id)
        new_pq = self._parent_qmodel_index(new_parent_id)

        if new_parent_id == old_parent_id:
            if old_row == new_row:
                self._sync_cache_for_parent(old_parent_id)
                return
            self.beginRemoveRows(old_pq, old_row, old_row)
            mid = (
                snapshot_old_parent_kids[:old_row]
                + snapshot_old_parent_kids[old_row + 1 :]
            )
            self._assign_parent_children_ids(old_parent_id, mid)
            self.endRemoveRows()

            insert_pos = new_row
            self.beginInsertRows(old_pq, insert_pos, insert_pos)
            self._sync_cache_for_parent(old_parent_id)
            self._payload_for(src_id)
            self.endInsertRows()
            return

        self.beginRemoveRows(old_pq, old_row, old_row)
        mid_old = (
            snapshot_old_parent_kids[:old_row]
            + snapshot_old_parent_kids[old_row + 1 :]
        )
        self._assign_parent_children_ids(old_parent_id, mid_old)
        self.endRemoveRows()

        before_new = [x for x in snapshot_new_parent_kids_before if x != src_id]
        self._assign_parent_children_ids(new_parent_id, before_new)
        self.beginInsertRows(new_pq, new_row, new_row)
        self._sync_cache_for_parent(new_parent_id)
        self._payload_for(src_id)
        self.endInsertRows()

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
        """
        在 VFS 已完成跨父节点 ``move`` 之后刷新视图（与拖放落盘逻辑一致）。

        调用方须在移动前保存「旧父、新父」的子 id 快照及 ``old_row``；``new_row`` 为移动后子节点在新父下的索引。
        """
        old_pq = self._parent_qmodel_index(old_parent_id)
        new_pq = self._parent_qmodel_index(new_parent_id)
        if old_parent_id != self._root_id and not old_pq.isValid():
            self.notify_folder_children_resync(old_parent_id)
            self.notify_folder_children_resync(new_parent_id)
            return
        if new_parent_id != self._root_id and not new_pq.isValid():
            self.notify_folder_children_resync(old_parent_id)
            self.notify_folder_children_resync(new_parent_id)
            return
        self._apply_drag_drop_remove_then_insert(
            old_parent_id,
            new_parent_id,
            old_row,
            new_row,
            snapshot_old_parent_kids,
            snapshot_new_parent_kids_before,
            child_id,
        )

    def _resolve_drop_parent(self, parent: QModelIndex) -> str:
        if not parent.isValid():
            return self._root_id
        ptr = parent.internalPointer()
        if isinstance(ptr, _ExcelSheetPayload):
            wb = self._vfs.get(ptr.workbook_id)
            if wb is None or wb.parent_id is None:
                return self._root_id
            return wb.parent_id
        if isinstance(ptr, _NodeIndexPayload):
            nid = ptr.node_id
            node = self._vfs.get(nid)
            if node is None:
                return self._root_id
            if node.is_folder:
                return node.id
            return node.parent_id or self._root_id
        return self._root_id

    def folder_id_for_external_file_drop(self, index: QModelIndex) -> str:
        """
        从系统拖入文件/文件夹时，根据 ``QTreeView.indexAt`` 得到的索引解析目标父文件夹 id。

        语义与行间节点拖放时 :meth:`dropMimeData` 使用的 ``_resolve_drop_parent`` 一致。
        """
        return self._resolve_drop_parent(index)


__all__ = ["VfsTreeModel", "MIME_NODE_ID", "MIME_NODE_IDS"]
