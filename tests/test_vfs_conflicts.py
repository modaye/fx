"""重名消解策略：新建文件夹与写入文件在 ``skip`` / ``overwrite`` / ``auto_rename`` 下的分支。"""

from __future__ import annotations

from dataclasses import replace
from datetime import datetime, timezone
from typing import Any

import pytest

from fx.domain.dtos import NodeDTO
from fx.domain.types import NodeKind
from fx.services.virtual_fs import VirtualFsService
from fx.services.vfs.conflicts import ConflictHost, ConflictResolver
from fx.services.vfs.spec import VirtualFsError

_MOMENT = datetime(2026, 5, 1, 12, 0, tzinfo=timezone.utc)
_PARENT = "docs"


def _dto(
    node_id: str,
    name: str,
    *,
    folder: bool,
    parent_id: str | None,
    extra: dict[str, Any] | None = None,
) -> NodeDTO:
    return NodeDTO(
        id=node_id,
        parent_id=parent_id,
        name=name,
        kind=NodeKind.FOLDER if folder else NodeKind.FILE,
        order_index=0,
        storage_key=None if folder else f"blobs/{node_id}",
        mime_type="inode/directory" if folder else "text/plain",
        size_bytes=None if folder else 1,
        extra=dict(extra or {}),
        created_at=_MOMENT,
        updated_at=_MOMENT,
    )


class _Host:
    """内存宿主：``docs`` 目录下的子节点集合由构造参数给出。"""

    def __init__(self, children: list[tuple[str, str, bool]] = ()) -> None:
        self._nodes: dict[str, NodeDTO] = {_PARENT: _dto(_PARENT, "docs", folder=True, parent_id="root")}
        for node_id, name, folder in children:
            self._nodes[node_id] = _dto(node_id, name, folder=folder, parent_id=_PARENT)
        self.created: list[tuple[str, bytes | None, dict[str, Any] | None]] = []
        self.written: list[tuple[str, bytes]] = []
        self.merged: list[tuple[str, dict[str, Any]]] = []
        self._seq = len(children)

    def get(self, node_id: str) -> NodeDTO | None:
        return self._nodes.get(node_id)

    def child_name_exists(self, parent_id: str | None, name: str, *, exclude_id: str | None = None) -> bool:
        return any(
            ch.name.casefold() == name.casefold() and ch.id != exclude_id
            for ch in self._nodes.values()
            if ch.parent_id == parent_id
        )

    def _find(self, name: str, *, folder: bool) -> NodeDTO | None:
        for ch in self._nodes.values():
            if ch.parent_id != _PARENT or ch.is_folder is not folder:
                continue
            if ch.name.casefold() == name.strip().casefold():
                return ch
        return None

    def find_child_file_by_name(self, parent_id: str, filename: str) -> NodeDTO | None:
        return self._find(filename, folder=False)

    def find_child_folder_by_name(self, parent_id: str, folder_name: str) -> NodeDTO | None:
        return self._find(folder_name, folder=True)

    def create_folder(self, parent_id: str, name: str) -> NodeDTO:
        self.created.append((name, None, None))
        return self._create(parent_id, name, folder=True)

    def create_file(
        self,
        parent_id: str,
        name: str,
        data: bytes | None = None,
        *,
        extra: dict[str, Any] | None = None,
    ) -> NodeDTO:
        self.created.append((name, data, extra))
        return self._create(parent_id, name, folder=False, data=data, extra=extra)

    def _create(
        self,
        parent_id: str,
        name: str,
        *,
        folder: bool,
        data: bytes | None = None,
        extra: dict[str, Any] | None = None,
    ) -> NodeDTO:
        if self.child_name_exists(parent_id, name):
            raise VirtualFsError("同级已存在同名节点")
        self._seq += 1
        node = _dto(f"new{self._seq}", name, folder=folder, parent_id=parent_id, extra=extra)
        self._nodes[node.id] = node
        return node

    def write_file_bytes(self, node_id: str, data: bytes) -> None:
        self.written.append((node_id, data))
        self._nodes[node_id] = replace(self._nodes[node_id], size_bytes=len(data))

    def merge_node_extra(self, node_id: str, patch: dict[str, Any]) -> NodeDTO:
        self.merged.append((node_id, patch))
        node = self._nodes[node_id]
        merged = replace(node, extra={**node.extra, **patch})
        self._nodes[node_id] = merged
        return merged


def test_virtual_fs_service_implements_every_conflict_host_member() -> None:
    missing = sorted(name for name in ConflictHost.__protocol_attrs__ if not hasattr(VirtualFsService, name))
    assert missing == []


class TestCreateFolder:
    def test_rejects_blank_name_and_bad_parent(self) -> None:
        svc = ConflictResolver(_Host())
        with pytest.raises(VirtualFsError, match="文件夹名为空"):
            svc.create_folder(_PARENT, "   ")
        with pytest.raises(VirtualFsError, match="父节点不存在或不是文件夹"):
            svc.create_folder("nope", "d1")

    def test_creates_directly_when_name_is_free(self) -> None:
        host = _Host()
        out = ConflictResolver(host).create_folder(_PARENT, "  d1  ")
        assert out.name == "d1"
        assert [c[0] for c in host.created] == ["d1"]

    def test_skip_returns_none_when_name_taken(self) -> None:
        host = _Host([("f1", "same", True)])
        assert ConflictResolver(host).create_folder(_PARENT, "same", "skip") is None
        assert host.created == []

    def test_overwrite_returns_existing_folder(self) -> None:
        host = _Host([("f1", "same", True)])
        out = ConflictResolver(host).create_folder(_PARENT, "same", "overwrite")
        assert out.id == "f1"
        assert host.created == []

    def test_overwrite_folder_over_file_raises(self) -> None:
        host = _Host([("f1", "same", False)])
        with pytest.raises(VirtualFsError, match="无法用文件夹覆盖"):
            ConflictResolver(host).create_folder(_PARENT, "same", "overwrite")

    def test_auto_rename_creates_unique_folder(self) -> None:
        host = _Host([("f1", "same", True)])
        out = ConflictResolver(host).create_folder(_PARENT, "same")
        assert out.name.startswith("same_")

    def test_unknown_strategy_normalizes_to_auto_rename(self) -> None:
        host = _Host([("f1", "same", True)])
        out = ConflictResolver(host).create_folder(_PARENT, "same", "weird-value")
        assert out.name.startswith("same_")


class TestWriteFile:
    def test_rejects_bad_parent(self) -> None:
        with pytest.raises(VirtualFsError, match="父节点不存在或不是文件夹"):
            ConflictResolver(_Host()).write_file("nope", "a.txt", b"x")

    def test_skip_existing_file(self) -> None:
        host = _Host([("f1", "a.txt", False)])
        assert ConflictResolver(host).write_file(_PARENT, "a.txt", b"x", conflict="skip") is None
        assert host.created == [] and host.written == []

    def test_overwrite_existing_file_updates_bytes_and_extra(self) -> None:
        host = _Host([("f1", "a.txt", False)])
        out = ConflictResolver(host).write_file(_PARENT, "a.txt", b"new", extra={"k": 1}, conflict="overwrite")
        assert host.written == [("f1", b"new")]
        assert host.merged == [("f1", {"k": 1})]
        assert out.id == "f1"
        assert out.size_bytes == 3
        assert out.extra == {"k": 1}

    def test_overwrite_existing_file_without_extra_skips_merge(self) -> None:
        host = _Host([("f1", "a.txt", False)])
        ConflictResolver(host).write_file(_PARENT, "a.txt", b"new", conflict="overwrite")
        assert host.merged == []

    def test_auto_rename_existing_file(self) -> None:
        host = _Host([("f1", "a.txt", False)])
        out = ConflictResolver(host).write_file(_PARENT, "a.txt", b"x")
        assert out.name.startswith("a_")
        assert out.name.endswith(".txt")
        assert host.created[0][1] == b"x"

    def test_skip_same_name_folder(self) -> None:
        host = _Host([("d1", "a.txt", True)])
        assert ConflictResolver(host).write_file(_PARENT, "a.txt", b"x", conflict="skip") is None

    def test_overwrite_file_over_folder_raises(self) -> None:
        host = _Host([("d1", "a.txt", True)])
        with pytest.raises(VirtualFsError, match="无法用文件覆盖"):
            ConflictResolver(host).write_file(_PARENT, "a.txt", b"x", conflict="overwrite")

    def test_auto_rename_against_same_name_folder(self) -> None:
        host = _Host([("d1", "a.txt", True)])
        out = ConflictResolver(host).write_file(_PARENT, "a.txt", b"x")
        assert out.name != "a.txt"
        assert out.name.startswith("a_")
