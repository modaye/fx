"""目录树模型的结构变更通知：把 VFS 增量事件换算成 Qt 的行变更与数据刷新序列。

通知逻辑只依赖宿主模型的少数能力（解析索引、``begin/endInsertRows``、全量重置），与
``QAbstractItemModel`` 契约分离后可用伪宿主测试；行缓存与 ``internalPointer`` 载荷对象仍由模型持有。
"""

from __future__ import annotations

from collections import deque
from typing import Protocol

from loguru import logger
from PySide6.QtCore import QModelIndex, Qt

from fx.services.excel_metadata import is_workbook_node
from fx.core.vfs.service import VirtualFsService
from fx.ui.tree_node_cache import TreeNodeCache
from fx.ui.tree_payload_registry import TreePayloadRegistry

__all__ = ["TreeModelHost", "TreeStructureNotifier"]


class TreeModelHost(Protocol):
    """结构通知需要的宿主模型能力。"""

    def root_id(self) -> str:
        """虚拟根节点 id。"""

    def index_for_node_id(self, node_id: str) -> QModelIndex:
        """按节点 id 解析模型索引；根节点与无法解析时返回无效索引。"""

    def invalidate_and_reset(self) -> None:
        """缓存与参数对不上时的全量重置。"""

    def defer_subtree_payload_drop(self, subtree_ids: frozenset[str]) -> None:
        """排到事件队列尾再释放子树索引载荷。"""

    def beginInsertRows(self, parent: QModelIndex, first: int, last: int) -> bool:
        """Qt：声明即将插入 ``parent`` 下的 ``first..last`` 行。"""

    def endInsertRows(self) -> None:
        """Qt：声明插入完成。"""

    def beginRemoveRows(self, parent: QModelIndex, first: int, last: int) -> bool:
        """Qt：声明即将移除 ``parent`` 下的 ``first..last`` 行。"""

    def endRemoveRows(self) -> None:
        """Qt：声明移除完成。"""

    def index(self, row: int, column: int, parent: QModelIndex) -> QModelIndex:
        """Qt：按行、列与父索引取索引。"""

    def emit_data_changed(self, top_left: QModelIndex, bottom_right: QModelIndex, roles: list[int]) -> None:
        """发出 ``dataChanged``。"""

    def rowCount(self, parent: QModelIndex) -> int:
        """Qt：父索引下的行数。工作簿 sheet 增减时用来算插入或删除。"""


class TreeStructureNotifier:
    """按 VFS 事件维护树视图结构，尽量保留展开状态。"""

    def __init__(
        self,
        host: TreeModelHost,
        vfs: VirtualFsService,
        nodes: TreeNodeCache,
        payloads: TreePayloadRegistry,
    ) -> None:
        self._host = host
        self._vfs = vfs
        self._nodes = nodes
        self._payloads = payloads

    def use_vfs(self, vfs: VirtualFsService) -> None:
        """切换工作空间后换用新的数据源。"""
        self._vfs = vfs

    def _visible_children(self, nodes: list) -> list:
        """目录树可见子节点。缓存有过滤时走缓存，否则至少去掉旁路标注文件。"""
        filt = getattr(self._nodes, "filter_nodes", None)
        if callable(filt):
            return list(filt(nodes))
        from fx.features.map.infrastructure.map_annotations.sidecar import visible_nodes

        return visible_nodes(list(nodes))

    def resync_children(self, parent_id: str) -> None:
        """
        将 ``parent_id`` 下**直接子节点**行与 VFS 当前列表对齐（整块 remove+insert），不 ``beginResetModel``。

        用于缓存与磁盘状态不一致、或无法安全单行 insert/remove 时的回退，语义类似 QFileSystemModel
        对单目录的刷新。
        """
        host = self._host
        pq = QModelIndex() if parent_id == self._host.root_id() else host.index_for_node_id(parent_id)
        if parent_id != self._host.root_id() and not pq.isValid():
            host.invalidate_and_reset()
            return

        new_kids = [n.id for n in self._visible_children(self._vfs.list_children_ordered(parent_id))]

        old_kids = self._nodes.peek_children(parent_id)
        if old_kids == new_kids:
            return

        old_n = len(old_kids) if old_kids else 0
        new_n = len(new_kids)

        if old_kids is None:
            self._nodes.reload_children(parent_id)
            for nid in new_kids:
                self._payloads.node_payload(nid)
            if new_n > 0:
                host.beginInsertRows(pq, 0, new_n - 1)
                host.endInsertRows()
            return

        removed_subtrees = [
            self._nodes.subtree_cached_ids(x)
            for x in old_kids
            if x not in new_kids
        ]

        if old_n > 0:
            host.beginRemoveRows(pq, 0, old_n - 1)
            self._nodes.forget_children(parent_id)
            host.endRemoveRows()

        for st in removed_subtrees:
            self._nodes.drop_subtree_keys(st)
            host.defer_subtree_payload_drop(st)

        self._nodes.reload_children(parent_id)
        for nid in new_kids:
            self._payloads.node_payload(nid)
        if new_n > 0:
            host.beginInsertRows(pq, 0, new_n - 1)
            host.endInsertRows()

    def node_inserted(self, parent_id: str, child_id: str) -> None:
        """在 VFS 已插入子节点后调用；若父级子列表尚未缓存则仅更新缓存（不 emit）。"""
        host = self._host
        kids_after = [n.id for n in self._visible_children(self._vfs.list_children_ordered(parent_id))]
        if child_id not in kids_after:
            return
        row = kids_after.index(child_id)
        pq = host.index_for_node_id(parent_id)
        old = self._nodes.peek_children(parent_id)
        expected_before = kids_after[:row] + kids_after[row + 1 :]
        if old is None:
            self._nodes.reload_children(parent_id)
            self._payloads.node_payload(child_id)
            return
        if old != expected_before:
            self.resync_children(parent_id)
            return
        host.beginInsertRows(pq, row, row)
        self._nodes.assign_children(parent_id, kids_after)
        node = self._vfs.get(child_id)
        if node is not None:
            self._nodes.remember_metadata(node)
        self._payloads.node_payload(child_id)
        host.endInsertRows()

    def subtree_inserted_bfs(self, start_parent_id: str, root_child_id: str) -> None:
        """导入目录树后自顶向下逐边插入，保留现有展开状态。"""
        dq: deque[tuple[str, str]] = deque([(start_parent_id, root_child_id)])
        while dq:
            p_nid, c_nid = dq.popleft()
            self.node_inserted(p_nid, c_nid)
            node = self._vfs.get(c_nid)
            if node is None or not node.is_folder:
                continue
            for ch in self._visible_children(self._vfs.list_children_ordered(c_nid)):
                dq.append((c_nid, ch.id))

    def node_removed(self, parent_id: str, child_id: str, row: int, subtree_ids: frozenset[str]) -> None:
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
        host = self._host
        pq = host.index_for_node_id(parent_id)
        if parent_id != self._host.root_id() and not pq.isValid():
            logger.warning(
                "notify_node_removed: 无法解析父索引 parent_id={} child_id={}，执行 invalidate_and_reset",
                parent_id,
                child_id,
            )
            host.invalidate_and_reset()
            return

        kids_before = self._nodes.peek_children(parent_id)
        if kids_before is None:
            logger.debug(
                "notify_node_removed: parent cache miss parent_id={} child_id={}，仅清理元数据",
                parent_id,
                child_id,
            )
            self._nodes.drop_subtree_keys(subtree_ids)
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
            host.invalidate_and_reset()
            return

        expected_after = kids_before[:row] + kids_before[row + 1 :]
        vfs_after = [n.id for n in self._visible_children(self._vfs.list_children_ordered(parent_id))]
        if expected_after != vfs_after:
            logger.warning(
                "notify_node_removed: 切片子列表与 VFS 不一致 parent_id={} expected={} vfs={}，执行 invalidate_and_reset",
                parent_id,
                expected_after,
                vfs_after,
            )
            host.invalidate_and_reset()
            return

        logger.debug(
            "notify_node_removed: removeRows parent_id={} row={} child_id={} subtree_size={}",
            parent_id,
            row,
            child_id,
            len(subtree_ids),
        )
        host.beginRemoveRows(pq, row, row)
        self._nodes.assign_children(parent_id, expected_after)
        self._nodes.drop_subtree_keys(subtree_ids)
        host.endRemoveRows()

    def node_renamed(self, node_id: str) -> None:
        """节点重命名后刷新显示与图标（扩展名/MIME 可能变）。"""
        self._nodes.drop_metadata(node_id)
        self._nodes.drop_workbook_sheets(node_id)
        self._payloads.drop_workbook_sheets(node_id)
        idx = self._host.index_for_node_id(node_id)
        if not idx.isValid():
            return
        roles = [
            Qt.ItemDataRole.DisplayRole,
            Qt.ItemDataRole.DecorationRole,
            Qt.ItemDataRole.ToolTipRole,
        ]
        self._host.emit_data_changed(idx, idx, roles)

    def workbook_bytes_changed(self, workbook_id: str) -> None:
        """工作簿文件字节更新后清除 sheet 缓存（如外部同步后刷新子行列表）。"""
        host = self._host
        pq = host.index_for_node_id(workbook_id)
        old_count = 0
        if pq.isValid():
            old_count = host.rowCount(pq)
        self._nodes.drop_workbook_sheets(workbook_id)
        if not pq.isValid():
            return
        new_count = len(self._nodes.sheets_of(workbook_id))
        if new_count > old_count:
            host.beginInsertRows(pq, old_count, new_count - 1)
            host.endInsertRows()
        elif new_count < old_count:
            host.beginRemoveRows(pq, new_count, old_count - 1)
            host.endRemoveRows()
        host.emit_data_changed(pq, pq, [Qt.ItemDataRole.DisplayRole])
        if new_count > 0:
            tl = host.index(0, 0, pq)
            br = host.index(new_count - 1, 0, pq)
            host.emit_data_changed(tl, br, [Qt.ItemDataRole.DisplayRole])

    def file_content_synced(self, node_id: str) -> None:
        """
        虚拟文件内容或 ``extra`` 元数据变更后更新视图；不重建整棵树。

        须先丢弃该节点的展示元数据缓存，否则 ``DecorationRole``（如 Word 校验红标）
        仍会使用旧的 ``extra``。Excel 工作簿另清 sheet 懒加载缓存。
        """
        self._nodes.drop_metadata(node_id)
        node = self._vfs.get(node_id)
        if node is None:
            return
        if is_workbook_node(node):
            self.workbook_bytes_changed(node_id)
            return
        idx = self._host.index_for_node_id(node_id)
        if idx.isValid():
            self._host.emit_data_changed(
                idx,
                idx,
                [
                    Qt.ItemDataRole.DisplayRole,
                    Qt.ItemDataRole.ToolTipRole,
                    Qt.ItemDataRole.DecorationRole,
                ],
            )

    def remove_then_insert_move(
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
        host = self._host
        self._nodes.assign_children(old_parent_id, list(snapshot_old_parent_kids))
        if new_parent_id != old_parent_id:
            self._nodes.assign_children(new_parent_id, list(snapshot_new_parent_kids_before))

        old_pq = host.index_for_node_id(old_parent_id)
        new_pq = host.index_for_node_id(new_parent_id)

        if new_parent_id == old_parent_id:
            if old_row == new_row:
                self._nodes.reload_children(old_parent_id)
                return
            host.beginRemoveRows(old_pq, old_row, old_row)
            mid = (
                snapshot_old_parent_kids[:old_row]
                + snapshot_old_parent_kids[old_row + 1 :]
            )
            self._nodes.assign_children(old_parent_id, mid)
            host.endRemoveRows()

            insert_pos = new_row
            host.beginInsertRows(old_pq, insert_pos, insert_pos)
            self._nodes.reload_children(old_parent_id)
            self._payloads.node_payload(src_id)
            host.endInsertRows()
            return

        host.beginRemoveRows(old_pq, old_row, old_row)
        mid_old = (
            snapshot_old_parent_kids[:old_row]
            + snapshot_old_parent_kids[old_row + 1 :]
        )
        self._nodes.assign_children(old_parent_id, mid_old)
        host.endRemoveRows()

        before_new = [x for x in snapshot_new_parent_kids_before if x != src_id]
        self._nodes.assign_children(new_parent_id, before_new)
        host.beginInsertRows(new_pq, new_row, new_row)
        self._nodes.reload_children(new_parent_id)
        self._payloads.node_payload(src_id)
        host.endInsertRows()

    def node_moved_cross_parent(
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
        host = self._host
        old_pq = host.index_for_node_id(old_parent_id)
        new_pq = host.index_for_node_id(new_parent_id)
        if old_parent_id != self._host.root_id() and not old_pq.isValid():
            self.resync_children(old_parent_id)
            self.resync_children(new_parent_id)
            return
        if new_parent_id != self._host.root_id() and not new_pq.isValid():
            self.resync_children(old_parent_id)
            self.resync_children(new_parent_id)
            return
        self.remove_then_insert_move(
            old_parent_id,
            new_parent_id,
            old_row,
            new_row,
            snapshot_old_parent_kids,
            snapshot_new_parent_kids_before,
            child_id,
        )
