"""VFS 可靠性：相同内容写回、blob 回收竞态、无总线快照、根下一次提交、提交后清理。"""

from __future__ import annotations

import threading
from pathlib import Path

import pytest
from sqlmodel import Session

from fx.core.events.workspace_types import NodeContentChanged
from fx.core.storage.blob_store import StoragePort
from fx.core.vfs.service import ROOT_NODE_ID, VirtualFsService
from fx.core.workspace.catalog import WorkspaceCatalog
from fx.core.workspace.versions import ContentVersions
from fx.persistence.session import catalog_engine, init_catalog_db


class _RecordingEvents:
    """同步记录已发布事件，供无界面测试断言。"""

    def __init__(self) -> None:
        self.events: list[object] = []

    def publish(self, event: object) -> None:
        self.events.append(event)


def _blob_path(root: Path, storage_key: str) -> Path:
    return root / storage_key


def test_delete_tampered_storage_key_does_not_remove_catalog(
    vfs_fixture: tuple[VirtualFsService, Session, Path],
) -> None:
    """节点 storage_key 被改成 catalog.db 时，删除节点不得删掉目录库。"""
    vfs, session, workspace_root = vfs_fixture
    node = vfs.create_file(ROOT_NODE_ID, "tampered.txt", b"payload")
    catalog = workspace_root / "catalog.db"
    assert catalog.is_file()
    vfs._repo.update_file_storage(node.id, "catalog.db", 7)  # noqa: SLF001
    session.commit()

    vfs.delete_subtree(node.id)

    assert catalog.is_file()
    assert vfs.get(node.id) is None


def test_rewrite_same_bytes_keeps_live_blob(vfs: VirtualFsService, workspace_root: Path) -> None:
    """未改内容再保存时，节点仍指向的 blob 不能被删掉。"""
    node = vfs.create_file(ROOT_NODE_ID, "same.txt", b"hello")
    key = vfs.get(node.id)
    assert key is not None and key.storage_key
    vfs.write_file_bytes(node.id, b"hello")
    assert vfs.read_file_bytes(node.id) == b"hello"
    assert _blob_path(workspace_root, key.storage_key).is_file()


def test_shared_blob_survives_when_one_node_changes(vfs: VirtualFsService) -> None:
    """两个节点共用一份内容时，改其中一个不得让另一个读失败。"""
    first = vfs.create_file(ROOT_NODE_ID, "a.txt", b"shared")
    second = vfs.create_file(ROOT_NODE_ID, "b.txt", b"shared")
    vfs.write_file_bytes(first.id, b"changed")
    assert vfs.read_file_bytes(second.id) == b"shared"
    assert vfs.read_file_bytes(first.id) == b"changed"


def test_snapshot_advances_without_event_bus(tmp_path: Path) -> None:
    """未注入事件总线时，写入仍须推进代次，快照不能继续返回旧字节。"""
    root = tmp_path / "workspace"
    root.mkdir()
    (root / "data").mkdir(parents=True)
    init_catalog_db(root)
    catalog = WorkspaceCatalog(root, versions=ContentVersions())
    try:
        vfs = catalog.vfs()
        node = vfs.create_file(ROOT_NODE_ID, "a.txt", b"v1")
        assert catalog.read_snapshot(node.id) == b"v1"
        vfs.write_file_bytes(node.id, b"v2")
        assert catalog.versions.current(node.id) > 0
        assert catalog.read_snapshot(node.id) == b"v2"
    finally:
        catalog.close()


def test_root_create_rolls_back_when_pin_last_fails(
    vfs: VirtualFsService,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """根下已有回收站时，置末失败必须连同新建一起回滚。"""
    vfs.ensure_recycle_bin_folder()
    original = vfs._bin.pin_last_under_root

    def _fail_pin() -> None:
        raise RuntimeError("pin failed")

    monkeypatch.setattr(vfs._bin, "pin_last_under_root", _fail_pin)
    with pytest.raises(RuntimeError, match="pin failed"):
        vfs.create_file(ROOT_NODE_ID, "rolled.txt", b"x")
    names = {child.name for child in vfs.list_children(ROOT_NODE_ID)}
    assert "rolled.txt" not in names
    monkeypatch.setattr(vfs._bin, "pin_last_under_root", original)
    created = vfs.create_folder(ROOT_NODE_ID, "kept")
    children = vfs.list_children_ordered(ROOT_NODE_ID)
    recycle = vfs.find_recycle_bin_folder()
    assert recycle is not None
    assert children[-1].id == recycle.id
    assert created.name == "kept"


def test_post_commit_cleanup_failure_still_publishes(
    workspace_root: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """提交成功后的引用计数失败不能挡住事件，也不能让调用方以为写入失败。"""
    engine = catalog_engine(workspace_root)
    session = Session(engine)
    events = _RecordingEvents()
    versions = ContentVersions()
    vfs = VirtualFsService(session, StoragePort(workspace_root), versions=versions, events=events)
    try:
        node = vfs.create_file(ROOT_NODE_ID, "note.txt", b"v1")
        events.events.clear()

        def _boom(storage_key: str, *, exclude_id: str | None = None) -> int:
            raise RuntimeError("count failed")

        monkeypatch.setattr(vfs._repo, "count_storage_key_users", _boom)
        vfs.write_file_bytes(node.id, b"v2")
        assert vfs.read_file_bytes(node.id) == b"v2"
        assert any(isinstance(event, NodeContentChanged) for event in events.events)
    finally:
        session.close()
        engine.dispose()


def test_blob_reuse_survives_concurrent_last_reference_delete(workspace_root: Path) -> None:
    """一套会话复用 blob 时，另一套会话删掉最后引用，提交后仍须能读到字节。"""
    engine = catalog_engine(workspace_root)
    session_a = Session(engine)
    session_b = Session(engine)
    vfs_a = VirtualFsService(session_a, StoragePort(workspace_root))
    vfs_b = VirtualFsService(session_b, StoragePort(workspace_root))
    try:
        original = vfs_a.create_file(ROOT_NODE_ID, "orig.txt", b"shared-bytes")
        session_b.expire_all()
        start = threading.Barrier(2)
        writer_error: list[BaseException] = []
        deleter_error: list[BaseException] = []
        reader_id: list[str] = []

        def _writer() -> None:
            try:
                start.wait(timeout=5)
                node = vfs_a.create_file(ROOT_NODE_ID, "copy.txt", b"shared-bytes")
                reader_id.append(node.id)
            except BaseException as exc:  # noqa: BLE001
                writer_error.append(exc)

        def _deleter() -> None:
            try:
                start.wait(timeout=5)
                vfs_b.delete_subtree(original.id)
            except BaseException as exc:  # noqa: BLE001
                deleter_error.append(exc)

        writer = threading.Thread(target=_writer)
        deleter = threading.Thread(target=_deleter)
        writer.start()
        deleter.start()
        writer.join(timeout=5)
        deleter.join(timeout=5)
        assert not writer_error
        assert not deleter_error
        assert reader_id
        session_a.expire_all()
        assert vfs_a.read_file_bytes(reader_id[0]) == b"shared-bytes"
    finally:
        session_a.close()
        session_b.close()
        engine.dispose()
