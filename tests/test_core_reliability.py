"""核心可靠性：会话开关重叠、单元工作保存点、blob 校验、提交回滚、任务身份与事件隔离。"""

from __future__ import annotations

import threading
import time
from collections.abc import Iterator
from pathlib import Path
from unittest.mock import MagicMock

import pandas as pd
import pytest

from fx.core.document.templates.base import RendererRegistry, TemplateFormat
from fx.core.events.contracts import InProcessEventBus, NodeContentChangedEvent
from fx.core.storage.blob_store import BlobIntegrityError, StoragePort
from fx.core.tasks.runtime import TaskRuntime, TaskState
from fx.core.vfs.service import ROOT_NODE_ID, VirtualFsService
from fx.core.workspace.catalog import WorkspaceCatalog
from fx.core.workspace.context import WorkspaceContext, WorkspaceState
from fx.core.workspace.registry import AppPaths, WorkspaceRegistryService
from fx.core.workspace.session import WorkspaceSession, WorkspaceSessionError
from fx.domain.template_generation import OUTPUT_FILENAME_COLUMN
from fx.features.batch_generation.infrastructure.batch_docx.service import BatchDocxGenerationService
from fx.persistence.session import Session, catalog_engine, registry_engine


@pytest.fixture
def registry(tmp_path: Path) -> Iterator[WorkspaceRegistryService]:
    app_paths = AppPaths(tmp_path / "appdata")
    service = WorkspaceRegistryService(app_paths)
    service.ensure_schema()
    try:
        yield service
    finally:
        registry_engine(app_paths.app_data_dir).dispose()


def test_close_during_opening_does_not_publish_open(
    registry: WorkspaceRegistryService,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """打开尚未完成时 close() 必须等到打开收口，且不得再发布 OPEN。"""
    created = registry.create_workspace("打开中关闭")
    session = WorkspaceSession(registry)
    entered = threading.Event()
    release = threading.Event()
    real_recover = VirtualFsService.recover_blob_commits
    open_error: list[BaseException] = []

    def _spy_recover(self: VirtualFsService) -> int:
        entered.set()
        assert release.wait(timeout=2)
        return real_recover(self)

    monkeypatch.setattr(VirtualFsService, "recover_blob_commits", _spy_recover)

    def _open() -> None:
        try:
            session.open(created.id)
        except BaseException as exc:  # noqa: BLE001
            open_error.append(exc)

    opener = threading.Thread(target=_open)
    opener.start()
    assert entered.wait(timeout=2)
    closer = threading.Thread(target=session.close)
    closer.start()
    time.sleep(0.05)
    release.set()
    opener.join(timeout=2)
    closer.join(timeout=2)
    assert not opener.is_alive()
    assert not closer.is_alive()
    assert session.state is WorkspaceState.CLOSED
    assert session.catalog is None
    assert open_error
    assert isinstance(open_error[0], WorkspaceSessionError)


def test_overlapping_close_closes_catalog_once(
    registry: WorkspaceRegistryService,
) -> None:
    """两次重叠 close() 只能关闭同一份 Catalog 一次。"""
    created = registry.create_workspace("重叠关闭")
    session = WorkspaceSession(registry)
    session.open(created.id)
    catalog = session.require_catalog()
    entered = threading.Event()
    release = threading.Event()
    calls = {"n": 0}
    real_close = WorkspaceCatalog.close

    def _spy_close(self: WorkspaceCatalog) -> None:
        calls["n"] += 1
        entered.set()
        assert release.wait(timeout=2)
        real_close(self)

    catalog.close = _spy_close.__get__(catalog, WorkspaceCatalog)  # type: ignore[method-assign]
    first = threading.Thread(target=session.close)
    first.start()
    assert entered.wait(timeout=2)
    second_done = threading.Event()

    def _second() -> None:
        session.close()
        second_done.set()

    second = threading.Thread(target=_second)
    second.start()
    time.sleep(0.05)
    assert not second_done.is_set()
    release.set()
    first.join(timeout=2)
    second.join(timeout=2)
    assert calls["n"] == 1
    assert session.state is WorkspaceState.CLOSED
    assert session.catalog is None


def test_open_load_active_failure_returns_to_closed(
    registry: WorkspaceRegistryService,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """读取活动工作区失败后会话必须回到 CLOSED，随后仍可再打开。"""
    created = registry.create_workspace("标记损坏")
    session = WorkspaceSession(registry)

    def _boom() -> str | None:
        raise ValueError("active marker broken")

    monkeypatch.setattr(registry, "load_active_workspace_id", _boom)
    with pytest.raises(ValueError, match="active marker broken"):
        session.open(created.id)
    assert session.state is WorkspaceState.CLOSED
    assert session.catalog is None
    monkeypatch.undo()
    session.open(created.id)
    try:
        assert session.state is WorkspaceState.OPEN
    finally:
        session.close()


def test_open_cleanup_close_failure_keeps_original_error(
    registry: WorkspaceRegistryService,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """打开失败后的 catalog.close() 再失败，仍回到 CLOSED，并抛出原始错误。"""
    created = registry.create_workspace("清理失败")
    session = WorkspaceSession(registry)

    def _fail_mark(workspace_id: str) -> None:
        raise RuntimeError("注册表打开标记失败")

    def _fail_close(self: WorkspaceCatalog) -> None:
        raise RuntimeError("catalog 关闭失败")

    monkeypatch.setattr(registry, "mark_opened", _fail_mark)
    monkeypatch.setattr(WorkspaceCatalog, "close", _fail_close)
    with pytest.raises(RuntimeError, match="注册表打开标记失败"):
        session.open(created.id)
    assert session.state is WorkspaceState.CLOSED
    assert session.catalog is None


def test_nested_unit_of_work_caught_inner_failure_does_not_commit(vfs: VirtualFsService) -> None:
    """内层单元工作失败即使被外层接住，内层写入也不能随外层提交。"""
    folder = vfs.create_folder(ROOT_NODE_ID, "输出")
    with vfs.unit_of_work():
        try:
            with vfs.unit_of_work():
                vfs.create_file(folder.id, "inner.txt", b"inner")
                raise RuntimeError("inner failed")
        except RuntimeError:
            pass
        vfs.create_file(folder.id, "outer.txt", b"outer")
    names = {node.name for node in vfs.list_children(folder.id)}
    assert names == {"outer.txt"}
    assert vfs.find_child_file_by_name(folder.id, "inner.txt") is None


def test_batch_row_partial_write_is_not_committed(
    vfs: VirtualFsService,
    workspace_root: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """批量生成某行在建目录后失败时，该行目录不能随整批提交；其他行仍继续。"""
    tpl = workspace_root / "tpl.docx"
    tpl.write_bytes(b"x")
    parent = vfs.create_folder(ROOT_NODE_ID, "proj")
    data = vfs.create_file(parent.id, "data.csv", b"a")
    df = pd.DataFrame(
        [
            {"模板文件": str(tpl.resolve()), OUTPUT_FILENAME_COLUMN: "ok.docx"},
            {"模板文件": str(tpl.resolve()), OUTPUT_FILENAME_COLUMN: "fail/x.docx"},
        ]
    )
    renderer = MagicMock()
    renderer.template_format = TemplateFormat.WORD
    renderer.extract_variables.return_value = {"名称"}

    def _render(
        tpl_path: Path,
        ctx: dict,
        local_out: Path,
        image_fields: object = None,
        **kwargs: object,
    ) -> None:
        del tpl_path, ctx, image_fields, kwargs
        local_out.write_bytes(b"doc")

    renderer.render_document.side_effect = _render
    registry = MagicMock(spec=RendererRegistry)
    registry.resolve.return_value = renderer
    svc = BatchDocxGenerationService(workspace_root)
    svc._registry = registry  # noqa: SLF001

    real_create = VirtualFsService.create_file

    def _create(self: VirtualFsService, parent_id: str, name: str, data: bytes | None = None, **kwargs: object):
        if name == "x.docx":
            raise RuntimeError("row write failed")
        return real_create(self, parent_id, name, data, **kwargs)

    monkeypatch.setattr(VirtualFsService, "create_file", _create)
    result = svc.run(
        vfs,
        data_node_id=data.id,
        df=df,
        row_indices=[0, 1],
        template_column="模板文件",
        output_filename_column=OUTPUT_FILENAME_COLUMN,
        output_parent_id=parent.id,
    )
    assert result.success == 1
    assert result.failed == 1
    names = {node.name for node in vfs.list_children(parent.id)}
    assert "ok.docx" in names
    assert "fail" not in names
    assert vfs.find_child_folder_by_name(parent.id, "fail") is None


def test_blob_read_and_reuse_reject_digest_mismatch(tmp_path: Path) -> None:
    """内容寻址 blob 被改坏后，读取和按大小复用都必须报完整性错误。"""
    port = StoragePort(tmp_path)
    payload = b"hello-blob"
    key = port.write_blob(payload)
    path = port.workspace_root / key
    path.write_bytes(b"HELLO-BLOB")
    with pytest.raises(BlobIntegrityError, match="不一致"):
        port.read_bytes(key)
    with pytest.raises(BlobIntegrityError, match="不一致"):
        port.write_blob(payload)


def test_copy_file_into_blob_hashes_in_one_pass_and_verifies(tmp_path: Path) -> None:
    """copy_file_into_blob 写入后的字节必须能通过键校验。"""
    port = StoragePort(tmp_path)
    source = tmp_path / "source.bin"
    source.write_bytes(b"copy-payload")
    key = port.copy_file_into_blob(source)
    assert port.read_bytes(key) == b"copy-payload"
    (port.workspace_root / key).write_bytes(b"COPY-PAYLOAD")
    with pytest.raises(BlobIntegrityError, match="不一致"):
        port.copy_file_into_blob(source)


def test_create_folder_commit_failure_rolls_back(
    vfs_fixture: tuple[VirtualFsService, Session, Path],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """非单元工作的 commit 失败后必须 rollback，会话还能继续写。"""
    vfs, session, _root = vfs_fixture

    def _boom() -> None:
        raise RuntimeError("commit failed")

    monkeypatch.setattr(session, "commit", _boom)
    with pytest.raises(RuntimeError, match="commit failed"):
        vfs.create_folder(ROOT_NODE_ID, "不会留下")
    monkeypatch.undo()
    folder = vfs.create_folder(ROOT_NODE_ID, "之后可写")
    assert vfs.get(folder.id) is not None
    assert vfs.find_child_folder_by_name(ROOT_NODE_ID, "不会留下") is None


def test_workspace_task_rejects_context_from_another_open(
    registry: WorkspaceRegistryService,
) -> None:
    """发放租约的会话必须拒绝不属于它的 WorkspaceContext。"""
    created = registry.create_workspace("身份")
    session = WorkspaceSession(registry)
    session.open(created.id)
    runtime = TaskRuntime()
    runtime.bind_workspace_session(session)
    stale = WorkspaceContext("other-workspace", 1, Path("."))
    try:
        with pytest.raises(RuntimeError, match="不一致"):
            runtime.start_handle("错身份", workspace=stale, binds_workspace=True)
        assert session.active_task_leases() == 0
        context = session.context
        assert context is not None
        handle = runtime.start_handle("对身份", workspace=context, binds_workspace=True)
        runtime.finish(handle.task_id, TaskState.SUCCEEDED)
    finally:
        if session.state is not WorkspaceState.CLOSED:
            session.begin_quiesce()
            session.close()


def test_duplicate_task_id_releases_lease_taken_before_register(
    registry: WorkspaceRegistryService,
) -> None:
    """登记失败时，启动前拿到的租约必须还回去。"""
    created = registry.create_workspace("租约登记")
    session = WorkspaceSession(registry)
    session.open(created.id)
    context = session.context
    assert context is not None
    runtime = TaskRuntime()
    runtime.bind_workspace_session(session)
    handle = runtime.start_handle("先登记", workspace=context, binds_workspace=True, task_id="same-id")
    try:
        with pytest.raises(RuntimeError, match="仍在运行"):
            runtime.start_handle("重复", workspace=context, binds_workspace=True, task_id="same-id")
        assert session.active_task_leases() == 1
        runtime.finish(handle.task_id, TaskState.SUCCEEDED)
        assert session.active_task_leases() == 0
    finally:
        runtime.finish(handle.task_id, TaskState.CANCELLED)
        if session.state is not WorkspaceState.CLOSED:
            session.begin_quiesce()
            session.close()


def test_in_process_bus_isolates_subscriber_failure() -> None:
    """一个订阅方抛错时，后续订阅方仍要收到事件。"""
    bus = InProcessEventBus()
    seen: list[object] = []

    def _boom(_event: object) -> None:
        raise RuntimeError("subscriber failed")

    bus.subscribe(_boom)
    bus.subscribe(seen.append)
    event = NodeContentChangedEvent("node-1", 1, "user")
    bus.publish(event)
    assert seen == [event]


def test_vfs_publish_failure_after_commit_does_not_fail_write(
    workspace_root: Path,
) -> None:
    """提交成功后的事件发布失败，不能让写入调用方以为写入失败。"""

    class _BoomBus:
        def publish(self, event: object) -> None:
            raise RuntimeError("publish failed")

    engine = catalog_engine(workspace_root)
    db = Session(engine)
    try:
        vfs = VirtualFsService(db, StoragePort(workspace_root), events=_BoomBus())
        node = vfs.create_file(ROOT_NODE_ID, "kept.txt", b"committed")
        assert vfs.get(node.id) is not None
        assert vfs.read_file_bytes(node.id) == b"committed"
    finally:
        db.close()
        engine.dispose()
