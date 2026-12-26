"""A 组可靠性：相同内容 blob、回收锁、无总线快照、根下一次提交、提交后仍发事件。"""

from __future__ import annotations

import threading
from pathlib import Path

import pytest

from fx.core.events.workspace_types import NodeContentChanged
from fx.core.vfs.recycle_bin import RecycleBinService
from fx.core.vfs.service import ROOT_NODE_ID, VirtualFsService
from fx.core.workspace.catalog import WorkspaceCatalog, open_workspace_vfs
from fx.core.workspace.versions import ContentVersions
from fx.persistence.repository import NodeRepository
from fx.persistence.session import init_catalog_db


class _RecordingBus:
    """同步记下已发布事件，供无 Qt 的提交后通知断言。"""

    def __init__(self) -> None:
        self.events: list[object] = []

    def publish(self, event: object) -> None:
        self.events.append(event)


def _open_catalog(root: Path, *, events: object | None = None) -> WorkspaceCatalog:
    """打开一份带共享代次的目录库。``events`` 为空时覆盖无总线路径。"""
    return WorkspaceCatalog(root, versions=ContentVersions(), events=events)  # type: ignore[arg-type]


def _prepare_workspace(tmp_path: Path) -> Path:
    root = tmp_path / "workspace"
    root.mkdir()
    (root / "data").mkdir(parents=True)
    init_catalog_db(root)
    return root


def _blob_path(root: Path, storage_key: str) -> Path:
    return root / storage_key


def test_same_content_write_keeps_live_blob(vfs: VirtualFsService, workspace_root: Path) -> None:
    """T-blob：相同内容写回后节点仍能读到字节，blob 文件仍在。"""
    node = vfs.create_file(ROOT_NODE_ID, "hello.txt", b"hello")
    assert node.storage_key is not None
    blob = _blob_path(workspace_root, node.storage_key)

    vfs.write_file_bytes(node.id, b"hello")

    assert vfs.read_file_bytes(node.id) == b"hello"
    assert blob.is_file()
    refreshed = vfs.get(node.id)
    assert refreshed is not None
    assert refreshed.storage_key == node.storage_key


def test_rewriting_one_shared_node_keeps_the_other(vfs: VirtualFsService) -> None:
    """T-blob：两个节点共享同一内容时，改其中一个，另一个仍能读。"""
    first = vfs.create_file(ROOT_NODE_ID, "a.txt", b"shared")
    second = vfs.create_file(ROOT_NODE_ID, "b.txt", b"shared")
    assert first.storage_key == second.storage_key

    vfs.write_file_bytes(first.id, b"changed")

    assert vfs.read_file_bytes(first.id) == b"changed"
    assert vfs.read_file_bytes(second.id) == b"shared"


def test_reuse_blob_survives_concurrent_last_reference_delete(tmp_path: Path) -> None:
    """T-race：一侧复用 blob 尚未提交时，另一侧删除最后引用，提交后仍能读到字节。"""
    root = _prepare_workspace(tmp_path)
    main = _open_catalog(root)
    worker = _open_catalog(root)
    payload = b"race-payload"
    blob_ready = threading.Event()
    allow_commit = threading.Event()
    created_id: list[str] = []
    errors: list[BaseException] = []
    try:
        kept = main.vfs().create_file(ROOT_NODE_ID, "keep.txt", payload)
        worker_vfs = worker.vfs()
        original_flush = worker_vfs._flush_if_needed

        def paused_flush() -> None:
            blob_ready.set()
            if not allow_commit.wait(timeout=10):
                raise TimeoutError("等待提交放行超时")
            original_flush()

        worker_vfs._flush_if_needed = paused_flush  # type: ignore[method-assign]

        def writer() -> None:
            try:
                node = worker_vfs.create_file(ROOT_NODE_ID, "reuse.txt", payload)
                created_id.append(node.id)
            except BaseException as exc:  # noqa: BLE001
                errors.append(exc)

        def deleter() -> None:
            try:
                if not blob_ready.wait(timeout=10):
                    raise TimeoutError("等待 blob 落盘超时")
                main.vfs().delete_subtree(kept.id)
            except BaseException as exc:  # noqa: BLE001
                errors.append(exc)

        writer_thread = threading.Thread(target=writer)
        deleter_thread = threading.Thread(target=deleter)
        writer_thread.start()
        deleter_thread.start()
        assert blob_ready.wait(timeout=10)
        # 无锁时删除会在提交前完成；有工作区锁时删除会等到提交后再继续。
        deleter_thread.join(timeout=0.5)
        allow_commit.set()
        writer_thread.join(timeout=10)
        deleter_thread.join(timeout=10)
        assert not writer_thread.is_alive()
        assert not deleter_thread.is_alive()
        assert errors == []
        assert created_id
        worker.session.expire_all()
        main.session.expire_all()
        assert worker.vfs().read_file_bytes(created_id[0]) == payload
        with open_workspace_vfs(root) as vfs:
            assert vfs.read_file_bytes(created_id[0]) == payload
    finally:
        allow_commit.set()
        worker.close()
        main.close()


def test_read_snapshot_advances_without_events(tmp_path: Path) -> None:
    """T-snap：构造 catalog 时不传 events，写入后快照与代次都前进。"""
    root = _prepare_workspace(tmp_path)
    catalog = WorkspaceCatalog(root, versions=ContentVersions())
    try:
        vfs = catalog.vfs()
        node = vfs.create_file(ROOT_NODE_ID, "snap.txt", b"v1")
        assert catalog.read_snapshot(node.id) == b"v1"
        before = catalog.versions.current(node.id)

        vfs.write_file_bytes(node.id, b"v2")

        assert catalog.versions.current(node.id) > before
        assert catalog.read_snapshot(node.id) == b"v2"
        assert vfs.read_file_bytes(node.id) == b"v2"
    finally:
        catalog.close()


def test_root_create_pins_recycle_bin_in_one_commit(vfs: VirtualFsService) -> None:
    """T-root：根下已有回收站时，新建成功则回收站仍在最后。"""
    recycle = vfs.ensure_recycle_bin_folder()
    folder = vfs.create_folder(ROOT_NODE_ID, "docs")
    created = vfs.create_file(ROOT_NODE_ID, "root.txt", b"root")

    ordered = vfs.list_children_ordered(ROOT_NODE_ID)
    assert ordered[-1].id == recycle.id
    names = {node.name for node in vfs.list_children(ROOT_NODE_ID)}
    assert folder.name in names
    assert created.name in names


def test_root_create_rolls_back_when_pin_fails(
    vfs: VirtualFsService,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """T-root：置末失败时创建与置末一起回滚，调用方看不到已创建节点。"""
    vfs.ensure_recycle_bin_folder()

    def boom(self: RecycleBinService) -> None:  # noqa: ARG001
        raise RuntimeError("置末失败")

    monkeypatch.setattr(RecycleBinService, "pin_last_under_root", boom)

    with pytest.raises(RuntimeError, match="置末失败"):
        vfs.create_file(ROOT_NODE_ID, "partial.txt", b"partial")
    with pytest.raises(RuntimeError, match="置末失败"):
        vfs.create_folder(ROOT_NODE_ID, "partial-dir")

    names = {node.name for node in vfs.list_children(ROOT_NODE_ID)}
    assert "partial.txt" not in names
    assert "partial-dir" not in names


def test_post_commit_cleanup_failure_still_publishes(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """T-cleanup：提交后引用计数失败时，内容已更新且订阅方仍收到变更。"""
    root = _prepare_workspace(tmp_path)
    bus = _RecordingBus()
    catalog = _open_catalog(root, events=bus)
    try:
        vfs = catalog.vfs()
        node = vfs.create_file(ROOT_NODE_ID, "note.txt", b"old")
        bus.events.clear()

        def boom(self: NodeRepository, storage_key: str, *, exclude_id: str | None = None) -> int:
            raise RuntimeError("引用计数失败")

        monkeypatch.setattr(NodeRepository, "count_storage_key_users", boom)

        with vfs.unit_of_work():
            vfs.write_file_bytes(node.id, b"new-bytes")

        assert vfs.read_file_bytes(node.id) == b"new-bytes"
        content_events = [event for event in bus.events if isinstance(event, NodeContentChanged)]
        assert content_events
        assert content_events[-1].node_id == node.id
    finally:
        catalog.close()
