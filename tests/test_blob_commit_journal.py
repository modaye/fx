"""BlobCommitJournal 损坏恢复与提交日志压缩。"""

from __future__ import annotations

import hashlib
import json
from pathlib import Path

import pytest

from fx.core.storage.blob_store import StoragePort
from fx.core.storage.commit_protocol import BlobCommitJournal
from fx.core.vfs.service import ROOT_NODE_ID
from fx.core.workspace.catalog import WorkspaceCatalog
from fx.core.workspace.registry import AppPaths, WorkspaceRegistryService
from fx.core.workspace.session import WorkspaceSession
from fx.domain.storage_spec import blob_rel_key_for
from fx.persistence.session import init_catalog_db


def _workspace(tmp_path: Path) -> Path:
    """准备带 catalog 与 data 目录的隔离工作空间。"""
    root = tmp_path / "workspace"
    root.mkdir()
    (root / "data").mkdir()
    init_catalog_db(root)
    return root


def _journal_path(root: Path) -> Path:
    return root / "data" / "blob_commit_journal.jsonl"


def _journal_lines(root: Path) -> list[str]:
    path = _journal_path(root)
    if not path.is_file():
        return []
    return [line for line in path.read_text(encoding="utf-8").splitlines() if line.strip()]


def _append_raw(root: Path, text: str) -> None:
    path = _journal_path(root)
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("a", encoding="utf-8") as handle:
        handle.write(text)


def _rewrite_journal(root: Path, text: str) -> None:
    path = _journal_path(root)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")


def test_append_writes_complete_flushed_line(tmp_path: Path) -> None:
    root = _workspace(tmp_path)
    journal = BlobCommitJournal(root)
    journal.record_prepared("data/blobs/aa/" + ("a" * 64))

    raw = _journal_path(root).read_text(encoding="utf-8")
    assert raw.endswith("\n")
    payload = json.loads(raw.splitlines()[0])
    assert payload == {
        "state": "prepared",
        "blob_key": "data/blobs/aa/" + ("a" * 64),
    }


def test_prepared_then_exit_reclaims_unreferenced_blob(tmp_path: Path) -> None:
    """字节已落盘并记 prepared 后进程退出：启动恢复应删除无人引用的 blob。"""
    root = _workspace(tmp_path)
    storage = StoragePort(root)
    key = storage.write_blob(b"crash-after-prepared")
    BlobCommitJournal(root).record_prepared(key)

    catalog = WorkspaceCatalog(root)
    try:
        removed = catalog.vfs().recover_blob_commits()
        assert removed == 1
        assert not storage.exists(key)
        assert BlobCommitJournal(root).pending_keys() == set()
    finally:
        catalog.close()


def test_sqlite_committed_without_journal_committed_keeps_blob(tmp_path: Path) -> None:
    """SQLite 已提交但 journal 仍停在 prepared：只补记恢复，不删已引用文件。"""
    root = _workspace(tmp_path)
    catalog = WorkspaceCatalog(root)
    try:
        vfs = catalog.vfs()
        node = vfs.create_file(ROOT_NODE_ID, "kept.txt", b"sqlite-committed")
        digest = hashlib.sha256(b"sqlite-committed").hexdigest()
        key = blob_rel_key_for(digest)
        _rewrite_journal(
            root,
            json.dumps({"state": "prepared", "blob_key": key}, ensure_ascii=False) + "\n",
        )

        removed = vfs.recover_blob_commits()
        assert removed == 0
        assert StoragePort(root).exists(key)
        assert vfs.read_file_bytes(node.id) == b"sqlite-committed"
        assert BlobCommitJournal(root).pending_keys() == set()
    finally:
        catalog.close()


def test_truncated_tail_does_not_block_pending_keys(tmp_path: Path) -> None:
    root = _workspace(tmp_path)
    storage = StoragePort(root)
    key = storage.write_blob(b"truncated-tail")
    journal = BlobCommitJournal(root)
    journal.record_prepared(key)
    _append_raw(root, '{"state": "prepared", "blob_key":')

    assert journal.pending_keys() == {key}


def test_truncated_tail_does_not_block_workspace_open(tmp_path: Path) -> None:
    """打开路径必须能消化尾行截断，并完成未引用 blob 的恢复。"""
    registry = WorkspaceRegistryService(AppPaths(tmp_path / "appdata"))
    registry.ensure_schema()
    summary = registry.create_workspace("截断日志")
    root = Path(summary.root_path)
    storage = StoragePort(root)
    key = storage.write_blob(b"open-with-truncated-journal")
    BlobCommitJournal(root).record_prepared(key)
    _append_raw(root, '{"state": "committed"')

    session = WorkspaceSession(registry)
    try:
        catalog = session.open(summary.id)
        assert not storage.exists(key)
        assert catalog.vfs().recover_blob_commits() == 0
        assert BlobCommitJournal(root).pending_keys() == set()
    finally:
        session.close()


def test_invalid_middle_line_is_skipped(tmp_path: Path) -> None:
    root = _workspace(tmp_path)
    storage = StoragePort(root)
    key = storage.write_blob(b"middle-corrupt")
    journal = BlobCommitJournal(root)
    journal.record_prepared(key)
    _append_raw(root, "this is not json\n")
    journal.record_committed(key)

    assert journal.pending_keys() == set()


def test_invalid_middle_line_does_not_block_recovery(tmp_path: Path) -> None:
    root = _workspace(tmp_path)
    storage = StoragePort(root)
    key = storage.write_blob(b"recover-after-middle-corrupt")
    journal = BlobCommitJournal(root)
    journal.record_prepared(key)
    _append_raw(root, "{not-json\n")

    catalog = WorkspaceCatalog(root)
    try:
        removed = catalog.vfs().recover_blob_commits()
        assert removed == 1
        assert not storage.exists(key)
        assert journal.pending_keys() == set()
    finally:
        catalog.close()


def test_shared_blob_survives_recovery(tmp_path: Path) -> None:
    """同一 blob 被多个节点引用时，prepared 恢复不得删除文件。"""
    root = _workspace(tmp_path)
    catalog = WorkspaceCatalog(root)
    try:
        vfs = catalog.vfs()
        first = vfs.create_file(ROOT_NODE_ID, "a.txt", b"shared-bytes")
        second = vfs.create_file(ROOT_NODE_ID, "b.txt", b"shared-bytes")
        digest = hashlib.sha256(b"shared-bytes").hexdigest()
        key = blob_rel_key_for(digest)
        _rewrite_journal(
            root,
            json.dumps({"state": "prepared", "blob_key": key}, ensure_ascii=False) + "\n",
        )

        removed = vfs.recover_blob_commits()
        assert removed == 0
        assert StoragePort(root).exists(key)
        assert vfs.read_file_bytes(first.id) == b"shared-bytes"
        assert vfs.read_file_bytes(second.id) == b"shared-bytes"
        assert BlobCommitJournal(root).pending_keys() == set()
    finally:
        catalog.close()


def test_recovery_is_idempotent_and_compacts_journal(tmp_path: Path) -> None:
    root = _workspace(tmp_path)
    storage = StoragePort(root)
    orphan = storage.write_blob(b"idempotent-orphan")
    journal = BlobCommitJournal(root)
    journal.record_prepared(orphan)
    journal.record_prepared(orphan)

    catalog = WorkspaceCatalog(root)
    try:
        vfs = catalog.vfs()
        node = vfs.create_file(ROOT_NODE_ID, "keep.txt", b"idempotent-keep")
        digest = hashlib.sha256(b"idempotent-keep").hexdigest()
        kept = blob_rel_key_for(digest)
        _append_raw(
            root,
            json.dumps({"state": "prepared", "blob_key": kept}, ensure_ascii=False) + "\n",
        )

        assert vfs.recover_blob_commits() == 1
        assert not storage.exists(orphan)
        assert storage.exists(kept)
        assert vfs.read_file_bytes(node.id) == b"idempotent-keep"
        assert journal.pending_keys() == set()
        compacted = _journal_lines(root)
        assert compacted == []

        assert vfs.recover_blob_commits() == 0
        assert vfs.recover_blob_commits() == 0
        assert storage.exists(kept)
        assert journal.pending_keys() == set()
        assert _journal_lines(root) == []
    finally:
        catalog.close()


def test_compact_keeps_only_pending_keys(tmp_path: Path) -> None:
    root = _workspace(tmp_path)
    journal = BlobCommitJournal(root)
    pending_key = "data/blobs/bb/" + ("b" * 64)
    settled_key = "data/blobs/cc/" + ("c" * 64)
    journal.record_prepared(settled_key)
    journal.record_committed(settled_key)
    journal.record_prepared(pending_key)
    journal.compact()

    lines = _journal_lines(root)
    assert len(lines) == 1
    assert json.loads(lines[0]) == {"state": "prepared", "blob_key": pending_key}
    assert journal.pending_keys() == {pending_key}


def test_invalid_utf8_line_is_skipped(tmp_path: Path) -> None:
    """日志出现非法 UTF-8 字节时，跳过坏行，其它有效记录仍可回放。"""
    root = _workspace(tmp_path)
    key = "data/blobs/ee/" + ("e" * 64)
    journal = BlobCommitJournal(root)
    journal.record_prepared(key)
    path = _journal_path(root)
    with path.open("ab") as handle:
        handle.write(b"\xff\xfe not utf-8\n")
    journal.record_committed(key)

    assert journal.pending_keys() == set()


def test_invalid_utf8_does_not_block_workspace_open(tmp_path: Path) -> None:
    """打开工作区时，字节级损坏不得阻断恢复。"""
    registry = WorkspaceRegistryService(AppPaths(tmp_path / "appdata"))
    registry.ensure_schema()
    summary = registry.create_workspace("字节损坏日志")
    root = Path(summary.root_path)
    storage = StoragePort(root)
    key = storage.write_blob(b"open-with-invalid-utf8")
    BlobCommitJournal(root).record_prepared(key)
    with _journal_path(root).open("ab") as handle:
        handle.write(b'{"state": "prepared", "blob_key": "\xff"}\n')

    session = WorkspaceSession(registry)
    try:
        catalog = session.open(summary.id)
        assert not storage.exists(key)
        assert catalog.vfs().recover_blob_commits() == 0
        assert BlobCommitJournal(root).pending_keys() == set()
    finally:
        session.close()


def test_journal_commit_mark_failure_keeps_sqlite_write_and_events(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """SQLite 已提交后 journal 标记失败：写入仍算成功，并继续发布事件。"""
    import pytest
    from sqlmodel import Session

    from fx.core.vfs.service import ROOT_NODE_ID, VirtualFsService
    from fx.persistence.session import catalog_engine

    root = _workspace(tmp_path)
    published: list[object] = []

    class _Bus:
        def publish(self, event: object) -> None:
            published.append(event)

    engine = catalog_engine(root)
    db = Session(engine)
    try:
        vfs = VirtualFsService(db, StoragePort(root), events=_Bus())

        def _boom(self: BlobCommitJournal, blob_key: str) -> None:
            raise OSError("journal disk full")

        monkeypatch.setattr(BlobCommitJournal, "record_committed", _boom)
        node = vfs.create_file(ROOT_NODE_ID, "kept.txt", b"committed-without-journal")
        assert vfs.read_file_bytes(node.id) == b"committed-without-journal"
        assert published
    finally:
        db.close()
        engine.dispose()


def test_complete_last_line_without_newline_is_applied(tmp_path: Path) -> None:
    """崩溃发生在写完 JSON、尚未写下换行时，完整记录仍应生效。"""
    root = _workspace(tmp_path)
    key = "data/blobs/dd/" + ("d" * 64)
    _rewrite_journal(
        root,
        json.dumps({"state": "prepared", "blob_key": key}, ensure_ascii=False),
    )
    assert BlobCommitJournal(root).pending_keys() == {key}
