"""回收站策略：置末排序、确保存在与软删除的边界（用内存目录树宿主验证，不入库）。"""

from __future__ import annotations

from dataclasses import replace
from datetime import datetime, timezone
from typing import Any

import pytest

from fx.domain.dtos import NodeDTO
from fx.domain.types import NodeKind
from fx.services.virtual_fs import VirtualFsService
from fx.services.vfs.recycle_bin import RecycleBinHost, RecycleBinService
from fx.services.vfs.spec import (
    FX_RECYCLE_BIN_MARKER_KEY,
    FX_TRASHED_FROM_PARENT_ID_KEY,
    RECYCLE_BIN_FOLDER_NAME,
    ROOT_NODE_ID,
    VirtualFsError,
)

_MOMENT = datetime(2026, 5, 1, 12, 0, tzinfo=timezone.utc)


class _Catalog:
    """只实现 :class:`RecycleBinHost` 的内存目录树。"""

    def __init__(self) -> None:
        self._nodes: dict[str, NodeDTO] = {
            ROOT_NODE_ID: self._make(ROOT_NODE_ID, "工作空间", folder=True, parent_id=None, order=0),
        }
        self._seq = 0
        self.order_calls: list[list[str]] = []

    def _make(
        self,
        node_id: str,
        name: str,
        *,
        folder: bool,
        parent_id: str,
        order: int,
        extra: dict[str, Any] | None = None,
    ) -> NodeDTO:
        return NodeDTO(
            id=node_id,
            parent_id=parent_id,
            name=name,
            kind=NodeKind.FOLDER if folder else NodeKind.FILE,
            order_index=order,
            storage_key=None if folder else f"blobs/{node_id}",
            mime_type="inode/directory" if folder else "text/plain",
            size_bytes=None if folder else 1,
            extra=dict(extra or {}),
            created_at=_MOMENT,
            updated_at=_MOMENT,
        )

    def add(self, parent_id: str, name: str, *, folder: bool, extra: dict[str, Any] | None = None) -> NodeDTO:
        self._seq += 1
        node_id = f"n{self._seq}"
        if self.child_name_exists(parent_id, name):
            raise VirtualFsError("同级已存在同名节点")
        order = len(self.list_children(parent_id))
        node = self._make(node_id, name, folder=folder, parent_id=parent_id, order=order, extra=extra)
        self._nodes[node_id] = node
        return node

    def add_folder(self, parent_id: str, name: str, **extra: Any) -> NodeDTO:
        return self.add(parent_id, name, folder=True, extra=extra or None)

    def add_file(self, parent_id: str, name: str) -> NodeDTO:
        return self.add(parent_id, name, folder=False)

    def get(self, node_id: str) -> NodeDTO | None:
        return self._nodes.get(node_id)

    def list_children(self, parent_id: str | None) -> list[NodeDTO]:
        kids = [n for n in self._nodes.values() if n.parent_id == parent_id]
        return sorted(kids, key=lambda n: (n.order_index, n.name))

    def child_name_exists(self, parent_id: str | None, name: str, *, exclude_id: str | None = None) -> bool:
        return any(
            ch.name.casefold() == name.casefold() and ch.id != exclude_id for ch in self.list_children(parent_id)
        )

    def is_descendant(self, ancestor_id: str, node_id: str) -> bool:
        cur = self._nodes.get(node_id)
        seen: set[str] = set()
        while cur is not None and cur.parent_id is not None and cur.id not in seen:
            seen.add(cur.id)
            if cur.parent_id == ancestor_id:
                return True
            cur = self._nodes.get(cur.parent_id)
        return False

    def create_folder(self, parent_id: str, name: str) -> NodeDTO:
        return self.add_folder(parent_id, name)

    def rename(self, node_id: str, new_name: str) -> NodeDTO:
        node = self._nodes[node_id]
        renamed = replace(node, name=new_name)
        self._nodes[node_id] = renamed
        return renamed

    def move(self, node_id: str, new_parent_id: str) -> NodeDTO:
        node = self._nodes[node_id]
        moved = replace(node, parent_id=new_parent_id, order_index=len(self.list_children(new_parent_id)))
        self._nodes[node_id] = moved
        return moved

    def apply_order_indices(self, ordered_ids: list[str]) -> None:
        self.order_calls.append(list(ordered_ids))
        for idx, nid in enumerate(ordered_ids):
            self._nodes[nid] = replace(self._nodes[nid], order_index=idx)

    def merge_node_extra(self, node_id: str, patch: dict[str, Any]) -> NodeDTO:
        node = self._nodes[node_id]
        merged = replace(node, extra={**node.extra, **patch})
        self._nodes[node_id] = merged
        return merged


def _bin(cat: _Catalog) -> NodeDTO:
    return cat.add_folder(ROOT_NODE_ID, RECYCLE_BIN_FOLDER_NAME, **{FX_RECYCLE_BIN_MARKER_KEY: True})


def test_virtual_fs_service_implements_every_recycle_bin_host_member() -> None:
    missing = sorted(name for name in RecycleBinHost.__protocol_attrs__ if not hasattr(VirtualFsService, name))
    assert missing == []


class TestFindAndOrder:
    def test_find_folder_prefers_marker(self) -> None:
        cat = _Catalog()
        marked = cat.add_folder(ROOT_NODE_ID, "垃圾桶", **{FX_RECYCLE_BIN_MARKER_KEY: True})
        cat.add_folder(ROOT_NODE_ID, RECYCLE_BIN_FOLDER_NAME)
        assert RecycleBinService(cat).find_folder().id == marked.id

    def test_find_folder_falls_back_to_fixed_name(self) -> None:
        cat = _Catalog()
        legacy = cat.add_folder(ROOT_NODE_ID, RECYCLE_BIN_FOLDER_NAME)
        assert RecycleBinService(cat).find_folder().id == legacy.id

    def test_find_folder_returns_none_when_absent(self) -> None:
        cat = _Catalog()
        cat.add_file(ROOT_NODE_ID, RECYCLE_BIN_FOLDER_NAME)
        assert RecycleBinService(cat).find_folder() is None

    def test_is_system_folder_only_matches_the_bin(self) -> None:
        cat = _Catalog()
        b = _bin(cat)
        other = cat.add_folder(ROOT_NODE_ID, "docs")
        svc = RecycleBinService(cat)
        assert svc.is_system_folder(b.id)
        assert not svc.is_system_folder(other.id)

    def test_order_for_ui_pins_bin_last_only_under_root(self) -> None:
        cat = _Catalog()
        first = cat.add_folder(ROOT_NODE_ID, "a")
        b = _bin(cat)
        last = cat.add_folder(ROOT_NODE_ID, "b")
        svc = RecycleBinService(cat)
        assert [n.id for n in svc.order_for_ui(ROOT_NODE_ID)] == [first.id, last.id, b.id]
        inside = svc.order_for_ui(b.id)
        assert inside == cat.list_children(b.id)

    def test_order_for_ui_unchanged_when_bin_already_last(self) -> None:
        cat = _Catalog()
        first = cat.add_folder(ROOT_NODE_ID, "a")
        b = _bin(cat)
        svc = RecycleBinService(cat)
        assert [n.id for n in svc.order_for_ui(ROOT_NODE_ID)] == [first.id, b.id]


class TestPinLastUnderRoot:
    def test_moves_bin_to_the_end(self) -> None:
        cat = _Catalog()
        b = _bin(cat)
        later = cat.add_folder(ROOT_NODE_ID, "a")
        RecycleBinService(cat).pin_last_under_root()
        assert cat.order_calls == [[later.id, b.id]]
        assert [n.id for n in cat.list_children(ROOT_NODE_ID)] == [later.id, b.id]

    def test_noop_when_bin_missing_or_already_last(self) -> None:
        cat = _Catalog()
        svc = RecycleBinService(cat)
        svc.pin_last_under_root()
        assert cat.order_calls == []
        cat.add_folder(ROOT_NODE_ID, "a")
        _bin(cat)
        svc.pin_last_under_root()
        assert cat.order_calls == []


class TestEnsureFolder:
    def test_creates_and_marks_when_absent(self) -> None:
        cat = _Catalog()
        dto = RecycleBinService(cat).ensure_folder()
        assert dto.name == RECYCLE_BIN_FOLDER_NAME
        assert dto.extra.get(FX_RECYCLE_BIN_MARKER_KEY) is True
        assert cat.order_calls == []

    def test_reuses_existing_and_repins(self) -> None:
        cat = _Catalog()
        b = _bin(cat)
        later = cat.add_folder(ROOT_NODE_ID, "a")
        dto = RecycleBinService(cat).ensure_folder()
        assert dto.id == b.id
        assert dto.extra.get(FX_RECYCLE_BIN_MARKER_KEY) is True
        assert cat.order_calls == [[later.id, b.id]]

    def test_uses_unique_name_when_fixed_name_taken_by_a_file(self) -> None:
        cat = _Catalog()
        cat.add_file(ROOT_NODE_ID, RECYCLE_BIN_FOLDER_NAME)
        dto = RecycleBinService(cat).ensure_folder()
        assert dto.name != RECYCLE_BIN_FOLDER_NAME
        assert dto.name.startswith(RECYCLE_BIN_FOLDER_NAME)
        assert dto.extra.get(FX_RECYCLE_BIN_MARKER_KEY) is True


class TestMoveToTrash:
    def test_rejects_root_missing_bin_and_already_trashed(self) -> None:
        cat = _Catalog()
        svc = RecycleBinService(cat)
        with pytest.raises(VirtualFsError, match="禁止删除根节点"):
            svc.move_to_trash(ROOT_NODE_ID)
        with pytest.raises(VirtualFsError, match="节点不存在"):
            svc.move_to_trash("nope")
        b = svc.ensure_folder()
        with pytest.raises(VirtualFsError, match="不能将回收站移入回收站"):
            svc.move_to_trash(b.id)
        inside = cat.add_file(b.id, "x.txt")
        with pytest.raises(VirtualFsError, match="已在回收站中"):
            svc.move_to_trash(inside.id)

    def test_records_origin_parent(self) -> None:
        cat = _Catalog()
        work = cat.add_folder(ROOT_NODE_ID, "work")
        f = cat.add_file(work.id, "a.txt")
        svc = RecycleBinService(cat)
        moved = svc.move_to_trash(f.id)
        assert moved.parent_id == svc.find_folder().id
        assert moved.extra.get(FX_TRASHED_FROM_PARENT_ID_KEY) == work.id

    def test_renames_on_conflict_inside_bin(self) -> None:
        cat = _Catalog()
        b = _bin(cat)
        cat.add_file(b.id, "same.txt")
        new = cat.add_file(ROOT_NODE_ID, "same.txt")
        moved = RecycleBinService(cat).move_to_trash(new.id)
        assert moved.name.startswith("same_")
        assert moved.parent_id == b.id
