"""TreeStructureNotifier：用伪宿主与伪缓存断言 Qt 行变更序列，以及真实模型满足宿主协议。"""

from __future__ import annotations

from types import SimpleNamespace

import pytest
from PySide6.QtCore import QModelIndex, Qt
from PySide6.QtGui import QStandardItemModel

from fx.services.virtual_fs import ROOT_NODE_ID, VirtualFsService
from fx.ui.tree_model import VfsTreeModel
from fx.ui.tree_structure import TreeModelHost, TreeStructureNotifier

_ROLES3 = (Qt.ItemDataRole.DisplayRole, Qt.ItemDataRole.DecorationRole, Qt.ItemDataRole.ToolTipRole)


class _Host:
    """只记录 Qt 结构变更调用的伪宿主；默认「VFS 里存在的节点都能解析到有效索引」。"""

    def __init__(self, store: QStandardItemModel, vfs: VirtualFsService) -> None:
        self._store = store
        self._vfs = vfs
        self.unresolvable: set[str] = set()
        self.calls: list[tuple[object, ...]] = []
        self.resets = 0
        self.drops: list[frozenset[str]] = []

    def root_id(self) -> str:
        return ROOT_NODE_ID

    def index_for_node_id(self, node_id: str) -> QModelIndex:
        if node_id == ROOT_NODE_ID or node_id in self.unresolvable or self._vfs.get(node_id) is None:
            return QModelIndex()
        return self._store.index(0, 0)

    def invalidate_and_reset(self) -> None:
        self.resets += 1

    def defer_subtree_payload_drop(self, subtree_ids: frozenset[str]) -> None:
        self.drops.append(subtree_ids)

    def beginInsertRows(self, parent: QModelIndex, first: int, last: int) -> bool:
        self.calls.append(("beginInsertRows", parent.isValid(), first, last))
        return True

    def endInsertRows(self) -> None:
        self.calls.append(("endInsertRows",))

    def beginRemoveRows(self, parent: QModelIndex, first: int, last: int) -> bool:
        self.calls.append(("beginRemoveRows", parent.isValid(), first, last))
        return True

    def endRemoveRows(self) -> None:
        self.calls.append(("endRemoveRows",))

    def index(self, row: int, column: int, parent: QModelIndex) -> QModelIndex:
        del parent
        return self._store.index(row, column)

    def emit_data_changed(self, top_left: QModelIndex, bottom_right: QModelIndex, roles: list[int]) -> None:
        self.calls.append(("dataChanged", top_left.isValid(), bottom_right.isValid(), tuple(roles)))

    def rowCount(self, parent: QModelIndex) -> int:
        del parent
        return self._store.rowCount()


class _Cache:
    """按需镜像 VFS 子列表的最小行缓存。"""

    def __init__(self, vfs: VirtualFsService) -> None:
        self._vfs = vfs
        self.children: dict[str, list[str]] = {}
        self.memorized: list[str] = []
        self.dropped_metadata: list[str] = []
        self.dropped_sheets: list[str] = []
        self.dropped_subtrees: list[frozenset[str]] = []

    def peek_children(self, parent_id: str) -> list[str] | None:
        cached = self.children.get(parent_id)
        return list(cached) if cached is not None else None

    def assign_children(self, parent_id: str, ids: list[str]) -> None:
        self.children[parent_id] = list(ids)

    def reload_children(self, parent_id: str) -> None:
        self.children[parent_id] = [n.id for n in self._vfs.list_children_ordered(parent_id)]

    def forget_children(self, parent_id: str) -> None:
        self.children.pop(parent_id, None)

    def subtree_cached_ids(self, node_id: str) -> frozenset[str]:
        return frozenset({node_id})

    def drop_subtree_keys(self, subtree_ids: frozenset[str]) -> None:
        self.dropped_subtrees.append(subtree_ids)

    def remember_metadata(self, node) -> None:  # noqa: ANN001
        self.memorized.append(node.id)

    def drop_metadata(self, node_id: str) -> None:
        self.dropped_metadata.append(node_id)

    def drop_workbook_sheets(self, node_id: str) -> None:
        self.dropped_sheets.append(node_id)

    def sheets_of(self, node_id: str) -> list[str]:
        return []


class _Payloads:
    def __init__(self) -> None:
        self.requested: list[str] = []
        self.sheet_drops: list[str] = []

    def node_payload(self, node_id: str) -> object:
        self.requested.append(node_id)
        return object()

    def drop_workbook_sheets(self, node_id: str) -> None:
        self.sheet_drops.append(node_id)


@pytest.fixture
def rig(vfs: VirtualFsService, qapp):  # noqa: ARG001
    host = _Host(QStandardItemModel(8, 1), vfs)
    cache = _Cache(vfs)
    payloads = _Payloads()
    notifier = TreeStructureNotifier(host, vfs, cache, payloads)  # type: ignore[arg-type]
    return SimpleNamespace(vfs=vfs, host=host, cache=cache, payloads=payloads, notifier=notifier)


class TestProtocol:
    def test_tree_model_satisfies_host_protocol(self) -> None:
        missing = [name for name in TreeModelHost.__protocol_attrs__ if not hasattr(VfsTreeModel, name)]
        assert missing == []


class TestResync:
    def test_first_load_inserts_whole_block(self, rig) -> None:
        folder = rig.vfs.create_folder(ROOT_NODE_ID, "资料")
        child = rig.vfs.create_folder(folder.id, "子")
        rig.notifier.resync_children(folder.id)
        assert rig.host.calls == [("beginInsertRows", True, 0, 0), ("endInsertRows",)]
        assert rig.cache.children[folder.id] == [child.id]
        assert rig.payloads.requested == [child.id]

    def test_root_children_use_invalid_parent(self, rig) -> None:
        folder = rig.vfs.create_folder(ROOT_NODE_ID, "资料")
        rig.notifier.resync_children(ROOT_NODE_ID)
        assert rig.host.calls == [("beginInsertRows", False, 0, 0), ("endInsertRows",)]
        assert rig.cache.children[ROOT_NODE_ID] == [folder.id]

    def test_unresolvable_parent_falls_back_to_reset(self, rig) -> None:
        folder = rig.vfs.create_folder(ROOT_NODE_ID, "资料")
        rig.host.unresolvable.add(folder.id)
        rig.notifier.resync_children(folder.id)
        assert rig.host.resets == 1 and rig.host.calls == []

    def test_identical_cache_does_nothing(self, rig) -> None:
        folder = rig.vfs.create_folder(ROOT_NODE_ID, "资料")
        rig.cache.assign_children(folder.id, [])
        rig.notifier.resync_children(folder.id)
        assert rig.host.calls == [] and rig.host.resets == 0

    def test_removals_defer_payload_drop(self, rig) -> None:
        folder = rig.vfs.create_folder(ROOT_NODE_ID, "资料")
        stale = rig.vfs.create_folder(folder.id, "旧的")
        rig.cache.assign_children(folder.id, [stale.id])
        rig.vfs.delete_subtree(stale.id)

        rig.notifier.resync_children(folder.id)
        assert rig.host.resets == 0
        assert rig.host.calls == [("beginRemoveRows", True, 0, 0), ("endRemoveRows",)]
        assert rig.host.drops == [frozenset({stale.id})]
        assert rig.cache.dropped_subtrees == [frozenset({stale.id})]


class TestInsertAndRemove:
    def test_aligned_cache_inserts_single_row(self, rig) -> None:
        folder = rig.vfs.create_folder(ROOT_NODE_ID, "资料")
        a = rig.vfs.create_file(folder.id, "a.txt", b"x")
        rig.cache.assign_children(folder.id, [])

        rig.notifier.node_inserted(folder.id, a.id)
        assert rig.host.calls == [("beginInsertRows", True, 0, 0), ("endInsertRows",)]
        assert rig.cache.children[folder.id] == [a.id]
        assert rig.cache.memorized == [a.id]
        assert rig.payloads.requested == [a.id]

    def test_unloaded_parent_only_fills_cache(self, rig) -> None:
        folder = rig.vfs.create_folder(ROOT_NODE_ID, "资料")
        a = rig.vfs.create_file(folder.id, "a.txt", b"x")
        rig.notifier.node_inserted(folder.id, a.id)
        assert rig.host.calls == []
        assert rig.cache.children[folder.id] == [a.id]

    def test_stale_cache_delegates_to_resync(self, rig) -> None:
        folder = rig.vfs.create_folder(ROOT_NODE_ID, "资料")
        a = rig.vfs.create_file(folder.id, "a.txt", b"x")
        rig.cache.assign_children(folder.id, ["ghost"])

        rig.notifier.node_inserted(folder.id, a.id)
        assert rig.host.calls == [
            ("beginRemoveRows", True, 0, 0),
            ("endRemoveRows",),
            ("beginInsertRows", True, 0, 0),
            ("endInsertRows",),
        ]

    def test_child_not_in_vfs_is_ignored(self, rig) -> None:
        folder = rig.vfs.create_folder(ROOT_NODE_ID, "资料")
        rig.cache.assign_children(folder.id, [])
        rig.notifier.node_inserted(folder.id, "gone")
        assert rig.host.calls == []

    def test_removal_slices_cache(self, rig) -> None:
        folder = rig.vfs.create_folder(ROOT_NODE_ID, "资料")
        a = rig.vfs.create_file(folder.id, "a.txt", b"x")
        b = rig.vfs.create_file(folder.id, "b.txt", b"y")
        rig.cache.assign_children(folder.id, [a.id, b.id])
        rig.vfs.delete_subtree(a.id)

        rig.notifier.node_removed(folder.id, a.id, 0, frozenset({a.id}))
        assert rig.host.calls == [("beginRemoveRows", True, 0, 0), ("endRemoveRows",)]
        assert rig.cache.children[folder.id] == [b.id]
        assert rig.cache.dropped_subtrees == [frozenset({a.id})]

    def test_row_mismatch_resets(self, rig) -> None:
        folder = rig.vfs.create_folder(ROOT_NODE_ID, "资料")
        a = rig.vfs.create_file(folder.id, "a.txt", b"x")
        rig.cache.assign_children(folder.id, [a.id])
        rig.vfs.delete_subtree(a.id)

        rig.notifier.node_removed(folder.id, a.id, 3, frozenset({a.id}))
        assert rig.host.resets == 1 and rig.host.calls == []

    def test_cache_miss_only_drops_keys(self, rig) -> None:
        folder = rig.vfs.create_folder(ROOT_NODE_ID, "资料")
        a = rig.vfs.create_file(folder.id, "a.txt", b"x")
        rig.vfs.delete_subtree(a.id)

        rig.notifier.node_removed(folder.id, a.id, 0, frozenset({a.id}))
        assert rig.host.resets == 0 and rig.host.calls == []
        assert rig.cache.dropped_subtrees == [frozenset({a.id})]


class TestRefreshAndMove:
    def test_renamed_emits_three_roles(self, rig) -> None:
        folder = rig.vfs.create_folder(ROOT_NODE_ID, "资料")
        rig.notifier.node_renamed(folder.id)
        assert rig.cache.dropped_metadata == [folder.id]
        assert rig.cache.dropped_sheets == [folder.id]
        assert rig.payloads.sheet_drops == [folder.id]
        assert rig.host.calls == [("dataChanged", True, True, _ROLES3)]

    def test_renamed_without_index_emits_nothing(self, rig) -> None:
        folder = rig.vfs.create_folder(ROOT_NODE_ID, "资料")
        rig.host.unresolvable.add(folder.id)
        rig.notifier.node_renamed(folder.id)
        assert rig.host.calls == []

    def test_content_synced_prefers_workbook_path(self, rig) -> None:
        book = rig.vfs.create_file(ROOT_NODE_ID, "表.xlsx", b"x")
        rig.notifier.file_content_synced(book.id)
        assert rig.cache.dropped_metadata == [book.id]
        assert rig.cache.dropped_sheets == [book.id]
        assert ("dataChanged", True, True, (Qt.ItemDataRole.DisplayRole,)) in rig.host.calls

    def test_content_synced_for_plain_file(self, rig) -> None:
        docx = rig.vfs.create_file(ROOT_NODE_ID, "稿.docx", b"x")
        rig.notifier.file_content_synced(docx.id)
        assert rig.host.calls == [
            (
                "dataChanged",
                True,
                True,
                (Qt.ItemDataRole.DisplayRole, Qt.ItemDataRole.ToolTipRole, Qt.ItemDataRole.DecorationRole),
            )
        ]
        assert rig.cache.dropped_sheets == []

    def test_missing_node_stops(self, rig) -> None:
        rig.notifier.file_content_synced("gone")
        assert rig.host.calls == [] and rig.cache.dropped_metadata == ["gone"]

    def test_same_parent_move_reinserts(self, rig) -> None:
        folder = rig.vfs.create_folder(ROOT_NODE_ID, "资料")
        a = rig.vfs.create_file(folder.id, "a.txt", b"x")
        b = rig.vfs.create_file(folder.id, "b.txt", b"y")
        rig.notifier.remove_then_insert_move(folder.id, folder.id, 0, 1, [a.id, b.id], [a.id, b.id], b.id)
        assert rig.host.calls == [
            ("beginRemoveRows", True, 0, 0),
            ("endRemoveRows",),
            ("beginInsertRows", True, 1, 1),
            ("endInsertRows",),
        ]

    def test_same_row_move_only_reloads(self, rig) -> None:
        folder = rig.vfs.create_folder(ROOT_NODE_ID, "资料")
        a = rig.vfs.create_file(folder.id, "a.txt", b"x")
        rig.notifier.remove_then_insert_move(folder.id, folder.id, 0, 0, [a.id], [a.id], a.id)
        assert rig.host.calls == [] and rig.cache.children[folder.id] == [a.id]

    def test_cross_parent_move_updates_both(self, rig) -> None:
        src = rig.vfs.create_folder(ROOT_NODE_ID, "甲")
        dst = rig.vfs.create_folder(ROOT_NODE_ID, "乙")
        a = rig.vfs.create_file(src.id, "a.txt", b"x")
        rig.vfs.move(a.id, dst.id)

        rig.notifier.remove_then_insert_move(src.id, dst.id, 0, 0, [a.id], [], a.id)
        assert rig.host.calls == [
            ("beginRemoveRows", True, 0, 0),
            ("endRemoveRows",),
            ("beginInsertRows", True, 0, 0),
            ("endInsertRows",),
        ]
        assert rig.cache.children[src.id] == [] and rig.cache.children[dst.id] == [a.id]

    def test_unresolvable_old_parent_resyncs_both(self, rig) -> None:
        src = rig.vfs.create_folder(ROOT_NODE_ID, "甲")
        dst = rig.vfs.create_folder(ROOT_NODE_ID, "乙")
        a = rig.vfs.create_file(src.id, "a.txt", b"x")
        rig.vfs.move(a.id, dst.id)
        rig.cache.assign_children(src.id, [a.id])
        rig.cache.assign_children(dst.id, [])
        rig.host.unresolvable.add(src.id)

        rig.notifier.node_moved_cross_parent(src.id, dst.id, a.id, 0, 0, [a.id], [])
        assert rig.host.resets == 1
        assert ("beginInsertRows", True, 0, 0) in rig.host.calls

    def test_resolvable_parents_use_move_sequence(self, rig) -> None:
        src = rig.vfs.create_folder(ROOT_NODE_ID, "甲")
        dst = rig.vfs.create_folder(ROOT_NODE_ID, "乙")
        a = rig.vfs.create_file(src.id, "a.txt", b"x")
        rig.vfs.move(a.id, dst.id)

        rig.notifier.node_moved_cross_parent(src.id, dst.id, a.id, 0, 0, [a.id], [])
        assert rig.host.calls == [
            ("beginRemoveRows", True, 0, 0),
            ("endRemoveRows",),
            ("beginInsertRows", True, 0, 0),
            ("endInsertRows",),
        ]
