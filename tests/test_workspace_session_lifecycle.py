"""WorkspaceSession 生命周期状态机：打开前置条件、写入门禁与新任务准入。"""

from __future__ import annotations

import threading
from collections.abc import Iterator
from pathlib import Path

import pytest

from fx.core.tasks.runtime import TaskRuntime, TaskState
from fx.core.vfs.service import ROOT_NODE_ID, VirtualFsError, VirtualFsService
from fx.core.workspace.catalog import WorkspaceCatalog
from fx.core.workspace.context import WorkspaceContext, WorkspaceState
from fx.core.workspace.registry import AppPaths, WorkspaceRegistryService
from fx.core.workspace.session import WorkspaceSession, WorkspaceSessionError
from fx.persistence.session import init_catalog_db, registry_engine


@pytest.fixture
def registry(tmp_path: Path) -> Iterator[WorkspaceRegistryService]:
    app_paths = AppPaths(tmp_path / "appdata")
    service = WorkspaceRegistryService(app_paths)
    service.ensure_schema()
    try:
        yield service
    finally:
        registry_engine(app_paths.app_data_dir).dispose()


def _close_for_reopen(session: WorkspaceSession) -> None:
    """按蓝图顺序把已打开会话收到 CLOSED，供再次 ``open()``。"""
    session.begin_quiesce()
    session.close()
    assert session.state is WorkspaceState.CLOSED


def test_open_requires_closed_session(registry: WorkspaceRegistryService) -> None:
    first = registry.create_workspace("甲")
    second = registry.create_workspace("乙")
    session = WorkspaceSession(registry)
    session.open(first.id)
    try:
        with pytest.raises(WorkspaceSessionError, match="关闭"):
            session.open(second.id)
        assert session.workspace_id == first.id
        assert session.state is WorkspaceState.OPEN
    finally:
        session.close()


def test_reopen_after_quiesce_drain_and_close(registry: WorkspaceRegistryService) -> None:
    first = registry.create_workspace("甲")
    second = registry.create_workspace("乙")
    session = WorkspaceSession(registry)
    session.open(first.id)
    first_context = session.context
    assert first_context is not None
    _close_for_reopen(session)

    session.open(second.id)
    try:
        second_context = session.context
        assert second_context is not None
        assert second_context.generation == first_context.generation + 1
        assert session.state is WorkspaceState.OPEN
        assert not session.accepts(first_context)
    finally:
        session.close()


def test_open_publishes_open_only_after_registry_succeeds(
    registry: WorkspaceRegistryService,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """注册表写入失败时不能先发布 OPEN，活动工作区标记也要回到打开前。"""
    first = registry.create_workspace("先打开")
    second = registry.create_workspace("后打开")
    session = WorkspaceSession(registry)
    session.open(first.id)
    session.begin_quiesce()
    session.close()
    previous_active = registry.load_active_workspace_id()
    assert previous_active == first.id
    seen: list[WorkspaceState] = []

    def _fail_mark(workspace_id: str) -> None:
        seen.append(session.state)
        assert not session.acquire_task_lease(WorkspaceContext(workspace_id, 1, Path(".")))
        raise RuntimeError("注册表打开标记失败")

    monkeypatch.setattr(registry, "mark_opened", _fail_mark)
    with pytest.raises(RuntimeError, match="注册表打开标记失败"):
        session.open(second.id)
    assert seen == [WorkspaceState.OPENING]
    assert session.state is WorkspaceState.CLOSED
    assert session.catalog is None
    assert not session.acquire_task_lease(WorkspaceContext(second.id, 1, Path(".")))
    assert registry.load_active_workspace_id() == previous_active


def test_opening_failure_returns_to_closed(
    registry: WorkspaceRegistryService,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    created = registry.create_workspace("会失败")
    session = WorkspaceSession(registry)

    def _boom(self: WorkspaceCatalog, *_args: object, **_kwargs: object) -> None:
        raise RuntimeError("catalog 打开失败")

    monkeypatch.setattr(WorkspaceCatalog, "__init__", _boom)
    with pytest.raises(RuntimeError, match="catalog 打开失败"):
        session.open(created.id)
    assert session.state is WorkspaceState.CLOSED
    assert session.catalog is None
    assert session.workspace_id is None


def test_write_guard_allows_open_and_quiescing(registry: WorkspaceRegistryService) -> None:
    created = registry.create_workspace("可写")
    session = WorkspaceSession(registry)
    session.open(created.id)
    context = session.context
    assert context is not None
    guard = session.write_guard_for(context)
    try:
        guard()
        session.require_vfs().create_file(ROOT_NODE_ID, "open.txt", b"open")
        session.begin_quiesce()
        assert session.state is WorkspaceState.QUIESCING
        guard()
        session.require_vfs().create_file(ROOT_NODE_ID, "quiesce.txt", b"drain")
    finally:
        session.close()


def test_write_guard_rejects_draining_and_closed(registry: WorkspaceRegistryService) -> None:
    created = registry.create_workspace("禁写")
    session = WorkspaceSession(registry)
    session.open(created.id)
    context = session.context
    assert context is not None
    guard = session.write_guard_for(context)
    observed: list[WorkspaceState] = []
    real_close = WorkspaceCatalog.close

    def _spy_close(self: WorkspaceCatalog) -> None:
        observed.append(session.state)
        with pytest.raises(VirtualFsError, match="不允许写入"):
            guard()
        real_close(self)

    session.begin_quiesce()
    catalog = session.require_catalog()
    catalog.close = _spy_close.__get__(catalog, WorkspaceCatalog)  # type: ignore[method-assign]
    session.close()
    assert observed == [WorkspaceState.DRAINING]
    assert session.state is WorkspaceState.CLOSED
    with pytest.raises(VirtualFsError, match="不允许写入"):
        guard()


def test_write_guard_rejects_opening(
    registry: WorkspaceRegistryService,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    created = registry.create_workspace("打开中")
    session = WorkspaceSession(registry)
    seen: list[WorkspaceState] = []
    real_recover = VirtualFsService.recover_blob_commits

    def _spy_recover(self: VirtualFsService) -> int:
        seen.append(session.state)
        guard = self._write_guard
        assert guard is not None
        with pytest.raises(VirtualFsError, match="不允许写入"):
            guard()
        return real_recover(self)

    monkeypatch.setattr(VirtualFsService, "recover_blob_commits", _spy_recover)
    session.open(created.id)
    try:
        assert seen
        assert all(state is WorkspaceState.OPENING for state in seen)
        assert session.state is WorkspaceState.OPEN
    finally:
        session.close()


def test_stale_generation_still_rejected_while_open(registry: WorkspaceRegistryService) -> None:
    first = registry.create_workspace("甲")
    second = registry.create_workspace("乙")
    session = WorkspaceSession(registry)
    session.open(first.id)
    stale = session.context
    assert stale is not None
    _close_for_reopen(session)
    session.open(second.id)
    try:
        guard = session.write_guard_for(stale)
        with pytest.raises(VirtualFsError, match="拒绝旧任务写入"):
            guard()
    finally:
        session.close()


def test_quiescing_refuses_new_workspace_tasks(registry: WorkspaceRegistryService) -> None:
    created = registry.create_workspace("静默")
    session = WorkspaceSession(registry)
    session.open(created.id)
    context = session.context
    assert context is not None
    runtime = TaskRuntime()
    runtime.bind_workspace_session(session)
    try:
        task_id, _token = runtime.start("打开中可启动", workspace=context, binds_workspace=True)
        runtime.finish(task_id, TaskState.SUCCEEDED)
        session.begin_quiesce()
        with pytest.raises(RuntimeError, match="拒绝新"):
            runtime.start("静默中新任务", workspace=context, binds_workspace=True)
        unbound_id, _unbound = runtime.start("本地文件任务", binds_workspace=False)
        runtime.finish(unbound_id, TaskState.SUCCEEDED)
        session.abort_quiesce()
        resumed_id, _resumed = runtime.start("取消静默后可启动", workspace=context, binds_workspace=True)
        runtime.finish(resumed_id, TaskState.SUCCEEDED)
    finally:
        session.close()


def test_close_refuses_while_task_lease_is_held(registry: WorkspaceRegistryService) -> None:
    """仍有任务租约时，close() 不能进入排空。"""
    created = registry.create_workspace("租约")
    session = WorkspaceSession(registry)
    session.open(created.id)
    context = session.context
    assert context is not None
    runtime = TaskRuntime()
    runtime.bind_workspace_session(session)
    handle = runtime.start_handle("占用关闭", workspace=context, binds_workspace=True)
    try:
        with pytest.raises(WorkspaceSessionError, match="任务"):
            session.close()
        assert session.state is WorkspaceState.OPEN
        runtime.finish(handle.task_id, TaskState.SUCCEEDED)
        session.close()
        assert session.state is WorkspaceState.CLOSED
    finally:
        if session.state is not WorkspaceState.CLOSED:
            runtime.finish(handle.task_id, TaskState.CANCELLED)
            session.close()


def test_finished_task_releases_the_session_that_granted_the_lease(
    registry: WorkspaceRegistryService,
) -> None:
    """换绑会话后，旧任务只能释放当初发给它租约的那个会话。"""
    first = registry.create_workspace("旧库")
    second = registry.create_workspace("新库")
    old_session = WorkspaceSession(registry)
    new_session = WorkspaceSession(registry)
    old_session.open(first.id)
    new_session.open(second.id)
    old_context = old_session.context
    new_context = new_session.context
    assert old_context is not None and new_context is not None
    runtime = TaskRuntime()
    runtime.bind_workspace_session(old_session)
    old_handle = runtime.start_handle("旧任务", workspace=old_context, binds_workspace=True)
    runtime.bind_workspace_session(new_session)
    new_handle = runtime.start_handle("新任务", workspace=new_context, binds_workspace=True)
    try:
        assert old_session.active_task_leases() == 1
        assert new_session.active_task_leases() == 1
        runtime.finish(old_handle.task_id, TaskState.SUCCEEDED)
        assert old_session.active_task_leases() == 0
        assert new_session.active_task_leases() == 1
        with pytest.raises(WorkspaceSessionError, match="任务"):
            new_session.close()
        runtime.finish(new_handle.task_id, TaskState.SUCCEEDED)
        assert new_session.active_task_leases() == 0
    finally:
        runtime.finish(old_handle.task_id, TaskState.CANCELLED)
        runtime.finish(new_handle.task_id, TaskState.CANCELLED)
        if old_session.state is not WorkspaceState.CLOSED:
            old_session.begin_quiesce()
            old_session.close()
        if new_session.state is not WorkspaceState.CLOSED:
            new_session.begin_quiesce()
            new_session.close()


def test_quiesce_and_task_admission_are_atomic(registry: WorkspaceRegistryService) -> None:
    """静默与任务准入共用同一生命周期锁，不能在 QUIESCING 后再登记新任务。"""
    import threading

    created = registry.create_workspace("竞态")
    session = WorkspaceSession(registry)
    session.open(created.id)
    context = session.context
    assert context is not None
    runtime = TaskRuntime()
    runtime.bind_workspace_session(session)
    started: list[str] = []
    rejected = {"n": 0}
    barrier = threading.Barrier(2)

    def _start_task() -> None:
        barrier.wait()
        try:
            handle = runtime.start_handle("并发启动", workspace=context, binds_workspace=True)
            started.append(handle.task_id)
        except RuntimeError:
            rejected["n"] += 1

    try:
        for _ in range(40):
            started.clear()
            rejected["n"] = 0
            if session.state is WorkspaceState.QUIESCING:
                session.abort_quiesce()
            worker = threading.Thread(target=_start_task)
            worker.start()
            barrier.wait()
            session.begin_quiesce()
            worker.join(timeout=2)
            assert not worker.is_alive()
            if started:
                # 若任务先拿到租约，静默后仍允许它跑完，但不能再开新任务。
                with pytest.raises(RuntimeError, match="拒绝新"):
                    runtime.start("静默后新任务", workspace=context, binds_workspace=True)
                runtime.finish(started[0], TaskState.SUCCEEDED)
            else:
                assert rejected["n"] == 1
            session.abort_quiesce()
    finally:
        if session.state is WorkspaceState.QUIESCING:
            session.abort_quiesce()
        for task_id in started:
            runtime.finish(task_id, TaskState.CANCELLED)
        session.close()


def test_session_properties_are_read_under_lifecycle_lock(
    registry: WorkspaceRegistryService,
) -> None:
    """T-session-lock：会话属性读取必须拿到生命周期锁。"""
    created = registry.create_workspace("加锁")
    session = WorkspaceSession(registry)
    session.open(created.id)
    held = threading.Event()
    release = threading.Event()
    finished = threading.Event()

    def _hold_lock() -> None:
        with session._lock:
            held.set()
            release.wait(timeout=5)

    holder = threading.Thread(target=_hold_lock)
    holder.start()
    try:
        assert held.wait(timeout=2)

        def _read_properties() -> None:
            _ = (
                session.workspace_id,
                session.generation,
                session.state,
                session.context,
                session.catalog,
                session.workspace_root,
            )
            finished.set()

        reader = threading.Thread(target=_read_properties)
        reader.start()
        assert not finished.wait(timeout=0.2)
        release.set()
        assert finished.wait(timeout=2)
        reader.join(timeout=2)
        assert not reader.is_alive()
    finally:
        release.set()
        holder.join(timeout=2)
        session.close()


def test_context_stays_consistent_during_open_and_close(
    registry: WorkspaceRegistryService,
) -> None:
    """T-session-lock：打开与关闭交错时，context 不能配上另一份 catalog。"""
    first = registry.create_workspace("甲")
    second = registry.create_workspace("乙")
    session = WorkspaceSession(registry)
    stop = threading.Event()
    mismatches: list[str] = []

    roots = {
        first.id: Path(first.root_path).resolve(),
        second.id: Path(second.root_path).resolve(),
    }

    def _read_context() -> None:
        while not stop.is_set():
            context = session.context
            if context is None:
                continue
            expected_root = roots.get(context.workspace_id)
            if expected_root is None:
                mismatches.append("context 读到未知工作区 id")
                continue
            if context.root_path.resolve() != expected_root:
                mismatches.append("context 读到新 id 配旧 catalog")
            if context.generation < 1:
                mismatches.append("context.generation 无效")

    reader = threading.Thread(target=_read_context)
    reader.start()
    try:
        for index in range(20):
            target = first.id if index % 2 == 0 else second.id
            session.open(target)
            session.begin_quiesce()
            session.close()
        stop.set()
        reader.join(timeout=2)
        assert not reader.is_alive()
        assert mismatches == []
    finally:
        stop.set()
        reader.join(timeout=2)
        if session.state is not WorkspaceState.CLOSED:
            session.close()


def test_catalog_close_disposes_engine_when_session_close_fails(tmp_path: Path) -> None:
    """T-catalog-close：session.close() 失败时仍必须 engine.dispose()。"""
    root = tmp_path / "workspace"
    root.mkdir()
    (root / "data").mkdir()
    init_catalog_db(root)
    catalog = WorkspaceCatalog(root)
    disposed = {"called": False}
    real_dispose = catalog._engine.dispose

    def _spy_dispose(*args: object, **kwargs: object) -> None:
        disposed["called"] = True
        real_dispose(*args, **kwargs)

    def _fail_close() -> None:
        raise RuntimeError("session close failed")

    catalog._engine.dispose = _spy_dispose  # type: ignore[method-assign]
    catalog.session.close = _fail_close  # type: ignore[method-assign]
    with pytest.raises(RuntimeError, match="session close failed"):
        catalog.close()
    assert disposed["called"] is True
    real_dispose()
