"""备份快照、导入补偿、租约原子准入、共享单元工作与 blob 日志键校验。"""

from __future__ import annotations

import sqlite3
import threading
import zipfile
from collections.abc import Iterator
from pathlib import Path

import pytest

from fx.core.storage.commit_protocol import BlobCommitJournal
from fx.core.tasks.runtime import TaskRuntime, TaskState
from fx.core.vfs.service import ROOT_NODE_ID
from fx.core.workspace.catalog import WorkspaceCatalog
from fx.core.workspace.context import WorkspaceState
from fx.core.workspace.registry import (
    AppPaths,
    WorkspaceRegistryService,
    export_workspace_to_zip,
    import_workspace_from_zip,
)
from fx.core.workspace.session import WorkspaceSession
from fx.core.workspace.template_library import TemplateLibraryService
from fx.persistence.session import init_catalog_db, init_registry_db, registry_engine


@pytest.fixture
def registry(tmp_path: Path) -> Iterator[WorkspaceRegistryService]:
    app_paths = AppPaths(tmp_path / "appdata")
    service = WorkspaceRegistryService(app_paths)
    service.ensure_schema()
    try:
        yield service
    finally:
        registry_engine(app_paths.app_data_dir).dispose()


def _close_session(session: WorkspaceSession) -> None:
    if session.state is WorkspaceState.QUIESCING:
        session.abort_quiesce()
    if session.state is not WorkspaceState.CLOSED:
        if session.state is WorkspaceState.OPEN:
            session.begin_quiesce()
        session.close()


def test_lease_check_and_acquire_cannot_straddle_workspace_switch(
    registry: WorkspaceRegistryService,
) -> None:
    """身份核对与租约登记必须一次完成，不能在切库后把旧身份的租约记到新打开上。"""
    first = registry.create_workspace("旧库")
    second = registry.create_workspace("新库")
    session = WorkspaceSession(registry)
    session.open(first.id)
    runtime = TaskRuntime()
    runtime.bind_workspace_session(session)
    stale = session.context
    assert stale is not None
    try:
        session.begin_quiesce()
        session.close()
        session.open(second.id)
        current = session.context
        assert current is not None
        with pytest.raises(RuntimeError, match="不一致"):
            session.acquire_task_lease(stale)
        with pytest.raises(RuntimeError, match="不一致"):
            runtime.start_handle("旧身份", workspace=stale, binds_workspace=True)
        assert session.active_task_leases() == 0
        handle = runtime.start_handle("新身份", workspace=current, binds_workspace=True)
        runtime.finish(handle.task_id, TaskState.SUCCEEDED)
        assert session.active_task_leases() == 0
    finally:
        _close_session(session)

    session.open(first.id)
    context = session.context
    assert context is not None
    started: list[str] = []
    rejected = {"n": 0}
    switch_error: list[BaseException] = []
    barrier = threading.Barrier(2)

    def _start_old() -> None:
        barrier.wait()
        try:
            handle = runtime.start_handle("并发旧身份", workspace=context, binds_workspace=True)
            started.append(handle.task_id)
        except RuntimeError:
            rejected["n"] += 1

    def _switch() -> None:
        barrier.wait()
        try:
            if session.state is WorkspaceState.OPEN:
                session.begin_quiesce()
            if session.state is not WorkspaceState.CLOSED:
                session.close()
            session.open(second.id)
        except BaseException as exc:  # noqa: BLE001
            switch_error.append(exc)

    try:
        for _ in range(30):
            started.clear()
            rejected["n"] = 0
            switch_error.clear()
            if session.state is not WorkspaceState.CLOSED:
                if session.active_task_leases():
                    for task_id in list(started):
                        runtime.finish(task_id, TaskState.CANCELLED)
                _close_session(session)
            session.open(first.id)
            context = session.context
            assert context is not None
            starter = threading.Thread(target=_start_old)
            switcher = threading.Thread(target=_switch)
            starter.start()
            switcher.start()
            starter.join(timeout=2)
            switcher.join(timeout=2)
            assert not starter.is_alive()
            assert not switcher.is_alive()
            if started:
                assert session.state is WorkspaceState.OPEN
                assert session.workspace_id == first.id
                assert session.active_task_leases() == 1
                runtime.finish(started[0], TaskState.SUCCEEDED)
            else:
                assert rejected["n"] == 1
                assert session.active_task_leases() == 0
            if session.workspace_id == second.id:
                assert session.active_task_leases() == 0
    finally:
        for task_id in started:
            runtime.finish(task_id, TaskState.CANCELLED)
        _close_session(session)


def test_second_vfs_cannot_commit_another_instances_unit_of_work(tmp_path: Path) -> None:
    """同一 catalog 会话上的第二份 VFS 不得提交另一份尚未结束的单元工作。"""
    root = tmp_path / "workspace"
    root.mkdir()
    (root / "data").mkdir()
    init_catalog_db(root)
    catalog = WorkspaceCatalog(root)
    try:
        first = catalog.vfs()
        second = catalog.vfs()
        folder = first.create_folder(ROOT_NODE_ID, "单元")
        with pytest.raises(RuntimeError, match="rollback"):
            with first.unit_of_work():
                first.create_file(folder.id, "from-a.txt", b"a")
                second.create_file(folder.id, "from-b.txt", b"b")
                raise RuntimeError("rollback")
        names = {node.name for node in catalog.vfs().list_children(folder.id)}
        assert "from-a.txt" not in names
        assert "from-b.txt" not in names
    finally:
        catalog.close()


def test_export_while_catalog_open_yields_readable_consistent_catalog(tmp_path: Path) -> None:
    """工作区仍打开时导出，备份里的 catalog 必须能独立打开并读到已提交节点。"""
    root = tmp_path / "live-ws"
    root.mkdir()
    (root / "data").mkdir()
    init_catalog_db(root)
    catalog = WorkspaceCatalog(root)
    try:
        node = catalog.vfs().create_file(ROOT_NODE_ID, "live.txt", b"snapshot-bytes")
        archive = tmp_path / "backup.tplx"
        export_workspace_to_zip(root, archive, template_library_root=tmp_path / "empty-library")
        with zipfile.ZipFile(archive, "r") as zipped:
            names = set(zipped.namelist())
        base = root.name
        assert f"{base}/catalog.db" in names
        assert f"{base}/catalog.db-wal" not in names
        assert f"{base}/catalog.db-shm" not in names
        extracted = tmp_path / "extracted"
        extracted.mkdir()
        with zipfile.ZipFile(archive, "r") as zipped:
            zipped.extractall(extracted)
        snapshot_db = extracted / base / "catalog.db"
        connection = sqlite3.connect(snapshot_db)
        try:
            rows = connection.execute("SELECT name FROM vfs_node WHERE id = ?", (node.id,)).fetchall()
        finally:
            connection.close()
        assert rows == [("live.txt",)]
        app_data = tmp_path / "imported-app"
        init_registry_db(app_data)
        summary = import_workspace_from_zip(
            app_data,
            archive,
            "从活库备份导入",
            template_library_root=tmp_path / "imported-library",
        )
        imported = WorkspaceCatalog(Path(summary.root_path))
        try:
            restored = imported.vfs().find_child_file_by_name(ROOT_NODE_ID, "live.txt")
            assert restored is not None
            assert imported.vfs().read_file_bytes(restored.id) == b"snapshot-bytes"
        finally:
            imported.close()
    finally:
        catalog.close()


def test_import_failure_removes_dest_and_leaves_template_library(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """导入在落地目录之后失败时，不得留下未注册目录，也不得改模板库。"""
    source = tmp_path / "source-ws"
    source.mkdir()
    (source / "data").mkdir()
    init_catalog_db(source)
    exported_library = tmp_path / "exported-library"
    incoming = tmp_path / "带来的.txt"
    incoming.write_text("come", encoding="utf-8")
    TemplateLibraryService(exported_library).add_template(incoming, "带来的")
    archive = tmp_path / "backup.tplx"
    export_workspace_to_zip(source, archive, template_library_root=exported_library)

    destination_library = tmp_path / "destination-library"
    local_only = tmp_path / "本地的.txt"
    local_only.write_text("stay", encoding="utf-8")
    TemplateLibraryService(destination_library).add_template(local_only, "本地的")
    before = {item.name for item in TemplateLibraryService(destination_library).list_templates()}

    app_data = tmp_path / "app"
    init_registry_db(app_data)
    workspaces = app_data / "workspaces"
    workspaces.mkdir(parents=True)

    def _boom(*_args: object, **_kwargs: object) -> None:
        raise RuntimeError("copy failed")

    monkeypatch.setattr("fx.core.workspace.registry.shutil.copytree", _boom)
    with pytest.raises(RuntimeError, match="copy failed"):
        import_workspace_from_zip(
            app_data,
            archive,
            "失败导入",
            template_library_root=destination_library,
        )
    leftover = [path for path in workspaces.iterdir()] if workspaces.exists() else []
    assert leftover == []
    after = {item.name for item in TemplateLibraryService(destination_library).list_templates()}
    assert after == before == {"本地的"}


def test_export_fails_when_snapshot_referenced_blob_disappears(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """快照 catalog 之后若仍被引用的 blob 消失，导出必须失败，且不得留下缺文件的备份。"""
    from fx.core.workspace import registry as registry_mod

    root = tmp_path / "live-ws"
    root.mkdir()
    (root / "data").mkdir()
    init_catalog_db(root)
    catalog = WorkspaceCatalog(root)
    try:
        node = catalog.vfs().create_file(ROOT_NODE_ID, "keep.txt", b"referenced-bytes")
        stored = catalog.vfs().get(node.id)
        assert stored is not None and stored.storage_key
        blob_path = root / stored.storage_key
        assert blob_path.is_file()
    finally:
        catalog.close()

    real_snapshot = registry_mod._snapshot_catalog_db

    def _snapshot_then_drop_blob(source_db: Path, dest_db: Path) -> None:
        real_snapshot(source_db, dest_db)
        blob_path.unlink()

    monkeypatch.setattr(registry_mod, "_snapshot_catalog_db", _snapshot_then_drop_blob)
    archive = tmp_path / "backup.tplx"
    with pytest.raises((FileNotFoundError, ValueError, OSError)):
        export_workspace_to_zip(root, archive, template_library_root=tmp_path / "empty-library")
    assert not archive.exists()


def test_export_overwrite_keeps_previous_backup_when_replace_fails(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """覆盖已有备份时若最终替换失败，上一份备份必须仍在。"""
    import os

    root = tmp_path / "live-ws"
    root.mkdir()
    (root / "data").mkdir()
    init_catalog_db(root)
    archive = tmp_path / "backup.tplx"
    export_workspace_to_zip(root, archive, template_library_root=tmp_path / "empty-library")
    original = archive.read_bytes()
    assert original

    def _boom(*_args: object, **_kwargs: object) -> None:
        raise OSError("replace failed")

    monkeypatch.setattr(os, "replace", _boom)
    with pytest.raises(OSError, match="replace failed"):
        export_workspace_to_zip(root, archive, template_library_root=tmp_path / "empty-library")
    assert archive.is_file()
    assert archive.read_bytes() == original


def test_journal_key_outside_blob_layout_does_not_delete_catalog(tmp_path: Path) -> None:
    """日志里的非 blob 键必须忽略，恢复时不得删除 catalog.db。"""
    root = tmp_path / "workspace"
    root.mkdir()
    (root / "data").mkdir()
    init_catalog_db(root)
    journal = BlobCommitJournal(root)
    journal.record_prepared("catalog.db")
    catalog = WorkspaceCatalog(root)
    try:
        removed = catalog.vfs().recover_blob_commits()
        assert removed == 0
        assert (root / "catalog.db").is_file()
        assert catalog.vfs().get(ROOT_NODE_ID) is not None
    finally:
        catalog.close()
