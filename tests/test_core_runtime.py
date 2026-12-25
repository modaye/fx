"""Phase 1 核心契约：可不启动界面测试。"""

from __future__ import annotations

import hashlib
from pathlib import Path

import pytest

from fx.core.events.workspace_types import NodeContentChanged, Origin
from fx.core.settings.ownership import SettingKind, classify_setting, extra_namespace_ok
from fx.core.storage.commit_protocol import BlobCommitJournal
from fx.core.tasks.runtime import ShutdownCoordinator, TaskRuntime, TaskState
from fx.core.workspace.context import WorkspaceContext, WorkspaceState
from fx.domain.storage_spec import blob_rel_key_for
from fx.persistence.session import init_catalog_db
from fx.core.vfs.service import ROOT_NODE_ID, VirtualFsError
from fx.core.workspace.catalog import WorkspaceCatalog
from fx.core.workspace.registry import AppPaths, WorkspaceRegistryService
from fx.core.workspace.session import WorkspaceSession
from fx.core.storage.blob_store import StoragePort


def test_workspace_session_increments_generation(tmp_path: Path) -> None:
    registry = WorkspaceRegistryService(AppPaths(tmp_path / "appdata"))
    registry.ensure_schema()
    first = registry.create_workspace("甲")
    second = registry.create_workspace("乙")
    session = WorkspaceSession(registry)
    try:
        session.open(first.id)
        first_context = session.context
        assert first_context is not None
        assert first_context.generation == 1
        assert session.state is WorkspaceState.OPEN
        session.begin_quiesce()
        session.close()
        session.open(second.id)
        second_context = session.context
        assert second_context is not None
        assert second_context.generation == 2
        assert not session.accepts(first_context)
        session.begin_quiesce()
        assert session.state is WorkspaceState.QUIESCING
    finally:
        session.close()
        assert session.state is WorkspaceState.CLOSED


def _reject_stale_write() -> None:
    raise VirtualFsError("工作区已重新打开，拒绝旧任务写入")


def test_stale_generation_cannot_write(tmp_path: Path) -> None:
    root = tmp_path / "workspace"
    root.mkdir()
    (root / "data").mkdir()
    init_catalog_db(root)
    catalog = WorkspaceCatalog(root)
    context = WorkspaceContext("ws", 1, root)
    catalog.bind_identity(
        "ws",
        1,
        write_guard=_reject_stale_write,
    )
    try:
        vfs = catalog.vfs()
        with pytest.raises(VirtualFsError, match="拒绝旧任务写入"):
            vfs.create_file(ROOT_NODE_ID, "a.txt", b"x")
        assert context.matches("ws", 1)
    finally:
        catalog.close()


def test_task_runtime_tracks_workspace_tasks() -> None:
    runtime = TaskRuntime()
    shutdown = ShutdownCoordinator(runtime)
    context = WorkspaceContext("ws", 3, Path("."))
    task_id, token = runtime.start("批量生成", workspace=context, binds_workspace=True)
    assert shutdown.blocking_tasks(context)[0].task_id == task_id
    assert runtime.accepts_write(context, task_id)
    assert shutdown.request_cancel_all(shutdown.blocking_tasks(context)) is None
    assert token.is_cancelled
    runtime.finish(task_id, TaskState.CANCELLED)
    assert shutdown.blocking_tasks(context) == ()


def test_blob_journal_recovers_uncommitted_key(tmp_path: Path) -> None:
    root = tmp_path / "workspace"
    root.mkdir()
    (root / "data").mkdir()
    init_catalog_db(root)
    storage = StoragePort(root)
    key = storage.write_blob(b"pending-bytes")
    journal = BlobCommitJournal(root)
    journal.record_prepared(key)
    catalog = WorkspaceCatalog(root)
    try:
        removed = catalog.vfs().recover_blob_commits()
        assert removed == 1
        assert not storage.exists(key)
        assert journal.pending_keys() == set()
        assert catalog.vfs().recover_blob_commits() == 0
    finally:
        catalog.close()


def test_committed_blob_survives_journal_recovery(tmp_path: Path) -> None:
    root = tmp_path / "workspace"
    root.mkdir()
    (root / "data").mkdir()
    init_catalog_db(root)
    catalog = WorkspaceCatalog(root)
    try:
        vfs = catalog.vfs()
        node = vfs.create_file(ROOT_NODE_ID, "keep.txt", b"keep-bytes")
        digest = hashlib.sha256(b"keep-bytes").hexdigest()
        key = blob_rel_key_for(digest)
        assert vfs.read_file_bytes(node.id) == b"keep-bytes"
        assert catalog.vfs().recover_blob_commits() == 0
        assert StoragePort(root).exists(key)
    finally:
        catalog.close()


def test_event_contract_is_plain_python() -> None:
    event = NodeContentChanged("n1", 2, Origin.IMPORT)
    assert event.event_name == "NodeContentChanged"
    assert event.topic.value == "content"


def test_setting_ownership_rules() -> None:
    assert classify_setting("preferences/theme") is SettingKind.USER
    assert classify_setting("workspace/last") is SettingKind.WORKSPACE
    assert classify_setting("feature.crossing_net.span") is SettingKind.FEATURE
    assert extra_namespace_ok("crossing_net.span")
    assert extra_namespace_ok("fx_legacy")
    assert not extra_namespace_ok("span")
