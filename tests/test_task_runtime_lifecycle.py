"""TaskRuntime 状态机、取消令牌、终态与 Qt Adapter 回写。"""

from __future__ import annotations

from pathlib import Path

import pytest
from PySide6.QtCore import QThread

from fx.core.tasks.runtime import (
    TaskRuntime,
    TaskState,
)
from fx.core.vfs.spec import VirtualFsError
from fx.core.workspace.context import WorkspaceContext
from fx.presentation.adapters.qt_task_runtime import BackgroundTaskBoard
from fx.presentation.adapters.qt_task_worker import TaskBoundMixin
from fx.presentation.adapters.qt_worker_lifecycle import stop_qthread


def test_start_returns_handle_with_context() -> None:
    runtime = TaskRuntime()
    context = WorkspaceContext("ws", 2, Path("."))
    handle = runtime.start_handle("批量生成", workspace=context, binds_workspace=True)
    assert handle.task_id
    assert handle.context.task_id == handle.task_id
    assert handle.context.workspace_id == "ws"
    assert handle.context.workspace_generation == 2
    assert handle.context.cancellation is handle.token
    snapshot = runtime.snapshot()
    assert snapshot[0].state is TaskState.RUNNING


def test_illegal_transition_from_terminal_is_rejected() -> None:
    runtime = TaskRuntime()
    handle = runtime.start_handle("导入")
    runtime.finish(handle.task_id, TaskState.SUCCEEDED)
    with pytest.raises(RuntimeError, match="终态"):
        runtime.request_cancel(handle.task_id)
    runtime.finish(handle.task_id, TaskState.FAILED)
    assert runtime.result_of(handle.task_id) is not None
    assert runtime.result_of(handle.task_id).state is TaskState.SUCCEEDED


def test_finish_only_applies_once() -> None:
    runtime = TaskRuntime()
    handle = runtime.start_handle("扫描")
    first = runtime.complete(handle.task_id, TaskState.FAILED, error="boom")
    second = runtime.complete(handle.task_id, TaskState.SUCCEEDED)
    assert first is True
    assert second is False
    result = runtime.result_of(handle.task_id)
    assert result is not None
    assert result.state is TaskState.FAILED
    assert result.error == "boom"


def test_cancel_blocks_write_guard() -> None:
    runtime = TaskRuntime()
    context = WorkspaceContext("ws", 1, Path("."))
    handle = runtime.start_handle("写入", workspace=context, binds_workspace=True)
    assert runtime.accepts_write(context, handle.task_id)
    handle.cancel()
    assert handle.token.is_cancelled
    assert not runtime.accepts_write(context, handle.task_id)
    runtime.finish(handle.task_id, TaskState.CANCELLED)
    assert not runtime.accepts_write(context, handle.task_id)


def test_quiescing_still_refuses_new_workspace_tasks() -> None:
    class _Gate:
        def __init__(self) -> None:
            self.open = True

        def accepts_new_tasks(self) -> bool:
            return self.open

        def acquire_task_lease(self, context: WorkspaceContext) -> bool:
            del context
            return self.open

        def release_task_lease(self) -> None:
            return None

    gate = _Gate()
    runtime = TaskRuntime(gate)
    context = WorkspaceContext("ws", 1, Path("."))
    runtime.start("打开时可启动", workspace=context, binds_workspace=True)
    gate.open = False
    with pytest.raises(RuntimeError, match="拒绝新任务"):
        runtime.start("静默中新任务", workspace=context, binds_workspace=True)
    unbound_id, _token = runtime.start("本地任务", binds_workspace=False)
    runtime.finish(unbound_id, TaskState.SUCCEEDED)


def test_adapter_untrack_records_real_terminal_state() -> None:
    board = BackgroundTaskBoard()
    running = {"ok": True, "bad": True, "stop": True}
    board.track("ok", name="成功", cancellable=True, workspace_bound=False, running=lambda: running["ok"])
    board.track("bad", name="失败", cancellable=True, workspace_bound=False, running=lambda: running["bad"])
    board.track("stop", name="取消", cancellable=True, workspace_bound=False, running=lambda: running["stop"])

    board.note_outcome("bad", TaskState.FAILED, error="失败了")
    board.request_cancel("stop")
    running["ok"] = False
    running["bad"] = False
    running["stop"] = False
    board.untrack("ok")
    board.untrack("bad")
    board.untrack("stop")

    assert board.runtime.result_of("ok").state is TaskState.SUCCEEDED
    assert board.runtime.result_of("bad").state is TaskState.FAILED
    assert board.runtime.result_of("stop").state is TaskState.CANCELLED
    assert board.runtime.snapshot() == ()


def test_adapter_cancel_sets_token_and_interruption(qtbot) -> None:  # noqa: ARG001
    class _Worker(QThread, TaskBoundMixin):
        def run(self) -> None:  # type: ignore[override]
            while not self.is_cancel_requested():
                self.msleep(10)

    board = BackgroundTaskBoard()
    worker = _Worker()
    handle = board.attach_worker(
        worker,
        task_id="preview-1",
        name="预览加载",
        cancellable=True,
        workspace_bound=False,
    )
    worker.start()
    qtbot.waitUntil(worker.isRunning, timeout=2000)
    assert board.cancel("preview-1") or board.request_cancel("preview-1")
    assert handle.token.is_cancelled
    qtbot.waitUntil(lambda: not worker.isRunning(), timeout=3000)
    assert worker.is_cancel_requested()
    board.complete_worker("preview-1", worker)
    result = board.runtime.result_of("preview-1")
    assert result is not None
    assert result.state is TaskState.CANCELLED


def test_stop_qthread_cancels_runtime_then_interrupts(qtbot) -> None:  # noqa: ARG001
    class _Worker(QThread, TaskBoundMixin):
        def run(self) -> None:  # type: ignore[override]
            while not self.is_cancel_requested():
                self.msleep(10)

    runtime = TaskRuntime()
    handle = runtime.start_handle("停止")
    worker = _Worker()
    worker.bind_task(handle.context, runtime)
    worker.start()
    qtbot.waitUntil(worker.isRunning, timeout=2000)
    assert stop_qthread(worker, cooperative_ms=1000, runtime=runtime, task_id=handle.task_id)
    assert handle.token.is_cancelled
    runtime.finish(handle.task_id, TaskState.CANCELLED)


def test_stop_qthread_cancels_bound_worker_without_explicit_runtime(qtbot) -> None:  # noqa: ARG001
    class _Worker(QThread, TaskBoundMixin):
        def run(self) -> None:  # type: ignore[override]
            while not self.is_cancel_requested():
                self.msleep(10)

    runtime = TaskRuntime()
    handle = runtime.start_handle("页签停止")
    worker = _Worker()
    worker.bind_task(handle.context, runtime)
    worker.start()
    qtbot.waitUntil(worker.isRunning, timeout=2000)
    assert stop_qthread(worker, cooperative_ms=1000)
    assert handle.token.is_cancelled
    runtime.finish(handle.task_id, TaskState.CANCELLED)


def test_cancelled_worker_write_guard_rejects_commit() -> None:
    runtime = TaskRuntime()
    context = WorkspaceContext("ws", 4, Path("."))
    handle = runtime.start_handle("导入", workspace=context, binds_workspace=True)

    class _Worker(TaskBoundMixin):
        def isInterruptionRequested(self) -> bool:
            return False

    worker = _Worker()
    worker.bind_task(handle.context, runtime)
    guarded = worker.guarded_vfs_open({"write_guard": lambda: None, "workspace_id": "ws"})
    guarded["write_guard"]()
    handle.cancel()
    with pytest.raises(VirtualFsError, match="取消"):
        guarded["write_guard"]()
