"""第二期：内容寻址 blob、引用计数、单元工作、只读快照、原子写。"""

from __future__ import annotations

import threading
from pathlib import Path

import pytest

from fx.domain.storage_spec import blob_rel_key_for, digest_from_blob_key, new_blob_rel_key
from fx.core.vfs.service import ROOT_NODE_ID, VirtualFsService
from fx.core.workspace.catalog import WorkspaceCatalog
from fx.core.workspace.versions import ContentVersions
from fx.core.events.workspace_types import (
    NodeContentChanged,
    Topic,
)
from fx.presentation.adapters.qt_workspace_events import QtWorkspaceEventAdapter
from fx.core.workspace.snapshots import WorkspaceSnapshots
from fx.core.storage.blob_store import StoragePort


def _pump(qapp, ms: int = 300) -> None:
    """跑事件循环，让排队投递与合并计时器都走完。"""
    import time

    deadline = time.monotonic() + ms / 1000.0
    while time.monotonic() < deadline:
        qapp.processEvents()
        time.sleep(0.01)


def test_blob_key_is_content_addressed_and_bucketed() -> None:
    """同一个摘要永远得到同一个键，并按前两位分子目录。"""
    digest = "ab" * 32
    key = blob_rel_key_for(digest)
    assert key == f"data/blobs/ab/{digest}"
    assert blob_rel_key_for(digest) == key
    assert digest_from_blob_key(key) == digest
    # 旧的随机键不是内容寻址。
    assert digest_from_blob_key(new_blob_rel_key()) is None


def test_same_bytes_share_one_blob(tmp_path: Path) -> None:
    """两个节点内容相同时只落一份字节。"""
    port = StoragePort(tmp_path)
    first = port.write_blob(b"same-payload")
    second = port.write_blob(b"same-payload")
    assert first == second
    assert port.read_bytes(first) == b"same-payload"
    files = [p for p in (tmp_path / "data" / "blobs").rglob("*") if p.is_file()]
    assert len(files) == 1


def test_write_bytes_is_atomic(tmp_path: Path) -> None:
    """写失败不会留下半个文件，成功后也不残留临时文件。"""
    port = StoragePort(tmp_path)
    key = new_blob_rel_key()
    port.write_bytes(key, b"payload")
    leftovers = [
        p.name
        for p in (tmp_path / "data" / "blobs").iterdir()
        if p.is_file() and p.name.startswith(".fx-tmp-")
    ]
    assert leftovers == []
    assert port.read_bytes(key) == b"payload"


def test_storage_port_rejects_unmanaged_keys(tmp_path: Path) -> None:
    """StoragePort 不得按 catalog.db 这类非托管键读写或删除。"""
    catalog = tmp_path / "catalog.db"
    catalog.write_bytes(b"keep-me")
    port = StoragePort(tmp_path)
    with pytest.raises(ValueError, match="托管|blob|storage_key"):
        port.read_bytes("catalog.db")
    with pytest.raises(ValueError, match="托管|blob|storage_key"):
        port.write_bytes("catalog.db", b"overwrite")
    with pytest.raises(ValueError, match="托管|blob|storage_key"):
        port.remove_file("catalog.db")
    assert catalog.read_bytes() == b"keep-me"


def test_delete_keeps_blob_used_by_another_node(vfs: VirtualFsService) -> None:
    """两个节点共用同一份内容时，删掉其中一个不能把 blob 一起删掉。"""
    folder = vfs.create_folder(ROOT_NODE_ID, "数据文件")
    payload = b"shared-bytes"
    first = vfs.create_file(folder.id, "a.xlsx", payload)
    second = vfs.create_file(folder.id, "b.xlsx", payload)
    assert first.storage_key == second.storage_key

    vfs.delete_subtree(first.id)
    assert vfs.read_file_bytes(second.id) == payload


def test_overwrite_does_not_touch_shared_blob(vfs: VirtualFsService) -> None:
    """改写一个节点时，不能把与它共用旧内容的另一个节点改掉。"""
    folder = vfs.create_folder(ROOT_NODE_ID, "数据文件")
    payload = b"original"
    first = vfs.create_file(folder.id, "a.xlsx", payload)
    second = vfs.create_folder(folder.id, "other")
    sibling = vfs.create_file(second.id, "b.xlsx", payload)
    assert first.storage_key == sibling.storage_key

    vfs.write_file_bytes(first.id, b"changed")
    assert vfs.read_file_bytes(first.id) == b"changed"
    assert vfs.read_file_bytes(sibling.id) == b"original"


def test_unit_of_work_commits_once_and_publishes_after(tmp_path: Path, qapp) -> None:  # noqa: ARG001
    """单元工作内多次写入只提交一次，事件在提交后才发。"""
    from PySide6.QtCore import QObject

    from fx.persistence.session import init_catalog_db

    root = tmp_path / "workspace"
    root.mkdir()
    (root / "data").mkdir(parents=True)
    init_catalog_db(root)
    events = QtWorkspaceEventAdapter()
    try:
        catalog = WorkspaceCatalog(root, events=events)
        try:
            vfs = catalog.vfs()
            folder = vfs.create_folder(ROOT_NODE_ID, "输出")
            seen: list[str] = []
            owner = QObject()
            events.subscribe(
                owner=owner,
                slot=lambda event: seen.append(event.node_id),
                topics={Topic.CONTENT},
                node_ids=None,
                coalesce_ms=0,
            )
            with vfs.unit_of_work():
                created = [vfs.create_file(folder.id, f"{i}.txt", f"row-{i}".encode()) for i in range(5)]
            _pump(qapp)

            # 五个文件都落库了，事件在提交之后统一投递。
            assert len(created) == 5
            assert len(seen) == 5
            for node in created:
                assert vfs.read_file_bytes(node.id) == f"row-{created.index(node)}".encode()
        finally:
            catalog.close()
    finally:
        events.close_all()


def test_unit_of_work_rollback_publishes_nothing(tmp_path: Path, qapp) -> None:  # noqa: ARG001
    """单元工作中途抛异常时整体回滚，订阅方一次都收不到。"""
    from PySide6.QtCore import QObject

    from fx.persistence.session import init_catalog_db

    root = tmp_path / "workspace"
    root.mkdir()
    (root / "data").mkdir(parents=True)
    init_catalog_db(root)
    events = QtWorkspaceEventAdapter()
    try:
        catalog = WorkspaceCatalog(root, events=events)
        try:
            vfs = catalog.vfs()
            folder = vfs.create_folder(ROOT_NODE_ID, "输出")
            seen: list[object] = []
            owner = QObject()
            events.subscribe(
                owner=owner,
                slot=seen.append,
                topics={Topic.CONTENT},
                coalesce_ms=0,
            )
            with pytest.raises(RuntimeError):
                with vfs.unit_of_work():
                    vfs.create_file(folder.id, "a.txt", b"a")
                    raise RuntimeError("中途失败")
            _pump(qapp)

            assert seen == []
            assert [n.name for n in vfs.list_children(folder.id)] == []
        finally:
            catalog.close()
    finally:
        events.close_all()


def test_nested_unit_of_work_joins_outer_transaction(tmp_path: Path) -> None:
    """嵌套单元工作并入外层，不重复提交。"""
    from fx.persistence.session import init_catalog_db

    root = tmp_path / "workspace"
    root.mkdir()
    (root / "data").mkdir(parents=True)
    init_catalog_db(root)
    catalog = WorkspaceCatalog(root)
    try:
        vfs = catalog.vfs()
        folder = vfs.create_folder(ROOT_NODE_ID, "输出")
        with vfs.unit_of_work():
            vfs.create_file(folder.id, "a.txt", b"a")
            with vfs.unit_of_work():
                vfs.create_file(folder.id, "b.txt", b"b")
        assert {n.name for n in vfs.list_children(folder.id)} == {"a.txt", "b.txt"}
    finally:
        catalog.close()


def test_snapshots_reuse_bytes_until_generation_changes() -> None:
    """代次不变时复用上次读到的字节，代次变了才重新读。"""
    snapshots = WorkspaceSnapshots()
    reads: list[int] = []

    def reader() -> bytes:
        reads.append(1)
        return b"payload"

    assert snapshots.load("n1", 1, reader) == b"payload"
    assert snapshots.load("n1", 1, reader) == b"payload"
    assert len(reads) == 1
    assert snapshots.load("n1", 2, reader) == b"payload"
    assert len(reads) == 2


def test_snapshots_are_thread_safe() -> None:
    """多个线程同时读写快照不出错。"""
    snapshots = WorkspaceSnapshots(max_items=2)
    errors: list[BaseException] = []

    def worker(index: int) -> None:
        try:
            for generation in range(50):
                snapshots.put(f"n{index % 3}", generation, b"x")
                snapshots.get(f"n{index % 3}", generation)
        except BaseException as exc:  # noqa: BLE001
            errors.append(exc)

    threads = [threading.Thread(target=worker, args=(i,)) for i in range(4)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()
    assert errors == []


def test_snapshot_forget_and_clear() -> None:
    """删除节点与切换工作区时快照被清掉。"""
    snapshots = WorkspaceSnapshots()
    snapshots.put("n1", 1, b"a")
    snapshots.forget("n1")
    assert snapshots.get("n1", 1) is None
    snapshots.put("n2", 1, b"b")
    snapshots.clear()
    assert snapshots.get("n2", 1) is None


def test_catalog_read_snapshot_reuses_until_write(tmp_path: Path) -> None:
    """catalog 的快照按代次复用；写入后代次推进，再读拿到新内容。"""
    from fx.persistence.session import init_catalog_db

    root = tmp_path / "workspace"
    root.mkdir()
    (root / "data").mkdir(parents=True)
    init_catalog_db(root)
    events = QtWorkspaceEventAdapter()
    try:
        catalog = WorkspaceCatalog(root, versions=ContentVersions(), events=events)
        try:
            vfs = catalog.vfs()
            node = vfs.create_file(ROOT_NODE_ID, "a.txt", b"v1")
            assert catalog.read_snapshot(node.id) == b"v1"
            assert catalog.read_snapshot(node.id) == b"v1"

            vfs.write_file_bytes(node.id, b"v2")
            assert catalog.read_snapshot(node.id) == b"v2"
        finally:
            catalog.close()
    finally:
        events.close_all()
