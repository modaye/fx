"""目录树内节点拖放：MIME 编解码、可放置判定、落点计算与落盘后的增量通知。

拖放规则只依赖两件事——按 ``QModelIndex`` 解析节点、按父目录增量刷新视图——与
``VfsTreeModel`` 的行缓存实现无关，因此单独成模块，可脱离 ``QTreeView`` 测试。
"""

from __future__ import annotations

from collections.abc import Iterable
from typing import Protocol

from loguru import logger
from PySide6.QtCore import QByteArray, QMimeData, QModelIndex, Qt, QTimer

from fx.domain.dtos import NodeDTO
from fx.core.vfs.service import VirtualFsService
from fx.ui.actions.delete import normalize_delete_targets
from fx.ui.sidebar_tree_debug import sidebar_tree_debug_enabled

MIME_NODE_ID = "application/x-fx-node-id"
MIME_NODE_IDS = "application/x-fx-node-ids"


def _visible_child_ids(vfs: VirtualFsService, parent_id: str) -> list[str]:
    """目录树上看得到的子节点。旁路标注文件不参与行号计算。"""
    from fx.features.map.infrastructure.map_annotations.sidecar import visible_nodes

    return [node.id for node in visible_nodes(list(vfs.list_children_ordered(parent_id)))]


def _order_keeping_hidden(vfs: VirtualFsService, parent_id: str, visible_order: list[str]) -> list[str]:
    """把隐藏的旁路文件接在可见顺序后面，满足排序接口要完整子节点集合。"""
    visible = set(visible_order)
    hidden = [node.id for node in vfs.list_children_ordered(parent_id) if node.id not in visible]
    return [*visible_order, *hidden]


def has_node_drag_formats(data: QMimeData | None) -> bool:
    """MIME 中是否带本树内部的节点拖放标记（区别于系统文件拖入）。"""
    if data is None:
        return False
    return data.hasFormat(MIME_NODE_IDS) or data.hasFormat(MIME_NODE_ID)


class TreeDragDropHost(Protocol):
    """拖放控制器需要的树模型能力。"""

    def vfs(self) -> VirtualFsService:
        """当前工作空间的虚拟文件系统。"""

    def root_id(self) -> str:
        """虚拟根节点 id；根自身不可拖动。"""

    def node_id_from_index(self, index: QModelIndex) -> str | None:
        """索引对应的节点 id；虚拟工作表行返回 ``None``。"""

    def resolve_drop_parent(self, index: QModelIndex) -> str:
        """落点索引解析成目标父文件夹 id。"""

    def notify_folder_children_resync(self, parent_id: str) -> None:
        """把某父目录的子行与 VFS 对齐。"""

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
        """以 remove + insert 通知单次移动，避免 ``beginMoveRows`` 坐标不一致。"""


class TreeDragDropController:
    """实现 ``QAbstractItemModel`` 拖放协议的那半边逻辑。"""

    def __init__(self, host: TreeDragDropHost) -> None:
        self._host = host

    def mime_types(self) -> list[str]:
        return [MIME_NODE_IDS, MIME_NODE_ID]

    def mime_data(self, indexes: Iterable[QModelIndex]) -> QMimeData:
        """将当前选中的多个树节点 id 写入 MIME（UTF-8 每行一个 id），并保留首项兼容旧格式。"""
        md = QMimeData()
        ordered: list[str] = []
        seen: set[str] = set()
        for idx in indexes:
            if not idx.isValid() or idx.column() != 0:
                continue
            nid = self._host.node_id_from_index(idx)
            if nid is None or nid in seen:
                continue
            if self._host.vfs().is_recycle_bin_root_folder(nid):
                continue
            seen.add(nid)
            ordered.append(nid)
        if not ordered:
            return md
        if sidebar_tree_debug_enabled():
            logger.debug("TreeDragDrop.mime_data n_indexes={} node_ids={}", len(ordered), ordered[:12])
        payload = "\n".join(ordered).encode("utf-8")
        md.setData(MIME_NODE_IDS, QByteArray(payload))
        md.setData(MIME_NODE_ID, QByteArray(ordered[0].encode("utf-8")))
        return md

    @staticmethod
    def parse_drag_source_ids(data: QMimeData) -> list[str]:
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
        vfs = self._host.vfs()
        root_id = self._host.root_id()
        raw_ids = self.parse_drag_source_ids(data)
        if not raw_ids:
            return None
        nodes: list[NodeDTO] = []
        seen: set[str] = set()
        for nid in raw_ids:
            if nid in seen:
                continue
            seen.add(nid)
            node = vfs.get(nid)
            if node is None or node.parent_id is None:
                continue
            if nid == root_id or vfs.is_recycle_bin_root_folder(nid):
                continue
            nodes.append(node)
        if not nodes:
            return None
        norm = normalize_delete_targets(vfs, nodes)
        out = [n.id for n in norm]
        return out or None

    def _is_target_under_any_moved_node(self, moved_ids: set[str], target_parent_id: str) -> bool:
        cur: str | None = target_parent_id
        seen = 0
        while cur is not None and seen < 65536:
            if cur in moved_ids:
                return True
            n = self._host.vfs().get(cur)
            if n is None:
                break
            cur = n.parent_id
            seen += 1
        return False

    def _drop_targets(self, data: QMimeData, target_parent_id: str) -> list[str] | None:
        """解析并校验本次拖放的源节点；``None`` 表示不可放置。"""
        if not has_node_drag_formats(data):
            return None
        norm_ids = self._normalized_drag_targets(data)
        if not norm_ids:
            return None
        if self._host.vfs().get(target_parent_id) is None:
            return None
        moved = set(norm_ids)
        if target_parent_id in moved:
            return None
        if self._is_target_under_any_moved_node(moved, target_parent_id):
            return None
        if len(norm_ids) > 1:
            parents = {self._host.vfs().get(nid).parent_id for nid in norm_ids}
            if None in parents or len(parents) != 1:
                return None
        return norm_ids

    def can_drop(
        self,
        data: QMimeData,
        action: Qt.DropAction,
        parent: QModelIndex,
    ) -> bool:
        if action != Qt.DropAction.MoveAction:
            return False
        return self._drop_targets(data, self._host.resolve_drop_parent(parent)) is not None

    def drop(
        self,
        data: QMimeData,
        action: Qt.DropAction,
        row: int,
        column: int,
        parent: QModelIndex,
    ) -> bool:
        if action != Qt.DropAction.MoveAction:
            return False
        target_parent_id = self._host.resolve_drop_parent(parent)
        if sidebar_tree_debug_enabled():
            logger.debug(
                "TreeDragDrop.drop row={} col={} parent_valid={} target_parent={}",
                row,
                column,
                parent.isValid(),
                target_parent_id,
            )
        norm_ids = self._drop_targets(data, target_parent_id)
        if norm_ids is None:
            return False
        if len(norm_ids) == 1:
            return self._drop_single_internal_node(norm_ids[0], row, target_parent_id)
        return self._drop_multiple_internal_nodes(norm_ids, row, target_parent_id)

    @staticmethod
    def qt_drop_insert_pos_same_parent(row: int, old_idx: int, dest_without_src: list[str]) -> int:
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
    def qt_drop_insert_pos_cross_parent(row: int, dest_before: list[str]) -> int:
        """跨文件夹：``dest_before`` 为移动前目标目录子节点（不含拖入项）。"""
        m = len(dest_before)
        if row < 0 or row > m:
            return m
        return min(max(0, row), m)

    @staticmethod
    def qt_drop_insert_pos_same_parent_multi(
        row: int, old_kids: list[str], block_ordered: list[str]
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

    def _drop_single_internal_node(self, src_id: str, row: int, target_parent_id: str) -> bool:
        """单节点树内拖放（保持原有增量 ``beginRemoveRows``/``beginInsertRows`` 路径）。"""
        node = self._host.vfs().get(src_id)
        if node is None or node.parent_id is None:
            return False
        old_parent_id = node.parent_id
        old_kids = _visible_child_ids(self._host.vfs(), old_parent_id)
        try:
            old_row = old_kids.index(src_id)
        except ValueError:
            return False

        if target_parent_id == src_id or self._host.vfs().get(target_parent_id) is None:
            return False
        if self._is_target_under_any_moved_node({src_id}, target_parent_id):
            return False

        pre_target = _visible_child_ids(self._host.vfs(), target_parent_id)
        snap_old = list(old_kids)
        snap_target_before = list(pre_target)

        same_parent = old_parent_id == target_parent_id
        try:
            if same_parent:
                dest_wo = [x for x in old_kids if x != src_id]
                insert_at = self.qt_drop_insert_pos_same_parent(row, old_row, dest_wo)
                reordered = dest_wo[:insert_at] + [src_id] + dest_wo[insert_at:]
                self._host.vfs().reorder_within_parent(
                    target_parent_id,
                    _order_keeping_hidden(self._host.vfs(), target_parent_id, reordered),
                )
            else:
                self._host.vfs().move(src_id, target_parent_id)
                insert_at = self.qt_drop_insert_pos_cross_parent(row, list(pre_target))
                kids_no = list(pre_target)
                insert_at = max(0, min(insert_at, len(kids_no)))
                reordered = kids_no[:insert_at] + [src_id] + kids_no[insert_at:]
                self._host.vfs().reorder_within_parent(
                    target_parent_id,
                    _order_keeping_hidden(self._host.vfs(), target_parent_id, reordered),
                )
        except Exception:  # noqa: BLE001
            return False

        final_new = _visible_child_ids(self._host.vfs(), target_parent_id)
        try:
            new_row = final_new.index(src_id)
        except ValueError:
            self._host.notify_folder_children_resync(old_parent_id)
            self._host.notify_folder_children_resync(target_parent_id)
            return True

        def _apply() -> None:
            self._host.apply_remove_then_insert_move(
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
        n0 = self._host.vfs().get(norm_ids[0])
        if n0 is None or n0.parent_id is None:
            return False
        old_parent_id = n0.parent_id
        same_parent = old_parent_id == target_parent_id
        old_kids = _visible_child_ids(self._host.vfs(), old_parent_id)
        blk = set(norm_ids)
        block_ordered = [x for x in old_kids if x in blk]
        if len(block_ordered) != len(norm_ids):
            return False

        pre_target = _visible_child_ids(self._host.vfs(), target_parent_id)
        try:
            if same_parent:
                insert_at, dest_wo = self.qt_drop_insert_pos_same_parent_multi(row, old_kids, block_ordered)
                reordered = dest_wo[:insert_at] + block_ordered + dest_wo[insert_at:]
                self._host.vfs().reorder_within_parent(
                    target_parent_id,
                    _order_keeping_hidden(self._host.vfs(), target_parent_id, reordered),
                )
            else:
                insert_at = self.qt_drop_insert_pos_cross_parent(row, list(pre_target))
                kids_no = list(pre_target)
                insert_at = max(0, min(insert_at, len(kids_no)))
                desired = kids_no[:insert_at] + block_ordered + kids_no[insert_at:]
                for sid in block_ordered:
                    self._host.vfs().move(sid, target_parent_id)
                self._host.vfs().reorder_within_parent(
                    target_parent_id,
                    _order_keeping_hidden(self._host.vfs(), target_parent_id, desired),
                )
        except Exception:  # noqa: BLE001
            return False

        def _apply() -> None:
            self._host.notify_folder_children_resync(old_parent_id)
            self._host.notify_folder_children_resync(target_parent_id)

        QTimer.singleShot(0, _apply)
        return True


__all__ = [
    "MIME_NODE_ID",
    "MIME_NODE_IDS",
    "TreeDragDropController",
    "TreeDragDropHost",
    "has_node_drag_formats",
]
