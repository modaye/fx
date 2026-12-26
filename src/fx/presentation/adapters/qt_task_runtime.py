"""Qt Task Adapter：把界面登记、取消、进度和结束回写 TaskRuntime。

主窗口只把取消请求转给这里。导入、转 PDF、双层 PDF 在启动时把自己的停止方法登记进来。
关窗和切工作区只看 TaskRuntime 快照，不再靠各 Controller 自己维护一份任务清单。
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from typing import Protocol

from PySide6.QtCore import QObject, QThread

from fx.core.tasks.runtime import (
    ShutdownCoordinator,
    TaskHandle,
    TaskRuntime,
    TaskState,
    WorkspaceTaskGate,
)
from fx.core.workspace.context import WorkspaceContext
from fx.presentation.adapters.qt_task_worker import TaskBoundMixin
from fx.presentation.adapters.qt_worker_lifecycle import stop_qthread

__all__ = [
    "ActiveTask",
    "BackgroundTaskBoard",
    "BackgroundTaskOwner",
    "ExclusiveBackgroundTask",
    "attach_task_worker",
    "exclusive_slot",
    "find_task_board",
]


@dataclass(frozen=True, slots=True)
class ActiveTask:
    """当前仍在运行的一项后台任务。"""

    task_id: str
    name: str
    cancellable: bool
    workspace_bound: bool


# 右键「转换为 PDF / 双层 PDF」占用的槽位名。同一窗口同时只允许各跑一个。
DOCX2PDF_SLOT = "docx2pdf"
LAYER_PDF_SLOT = "layer-pdf"


class BackgroundTaskOwner(Protocol):
    """持有任务板的窗口。"""

    @property
    def background_tasks(self) -> BackgroundTaskBoard:
        """状态栏「取消」查找停止回调的登记表。"""


class ExclusiveBackgroundTask:
    """窗口级互斥任务：占用期间状态栏取消会停掉这个 worker。"""

    def __init__(
        self,
        board: BackgroundTaskBoard,
        *,
        cooperative_ms: int,
        terminate_wait_ms: int,
        on_aborted: Callable[[], None] | None = None,
        allow_terminate: bool = False,
    ) -> None:
        self._board = board
        self._cooperative_ms = cooperative_ms
        self._terminate_wait_ms = terminate_wait_ms
        self._on_aborted = on_aborted
        self._allow_terminate = allow_terminate
        self._task_id: str | None = None
        self._worker: QThread | None = None
        self._cleanup: Callable[[], None] | None = None
        self._status_bar: object | None = None

    def is_running(self) -> bool:
        worker = self._worker
        return worker is not None and worker.isRunning()

    def occupy(
        self,
        *,
        task_id: str,
        worker: QThread,
        cleanup: Callable[[], None] | None,
        status_bar: object | None,
        name: str | None = None,
        workspace_bound: bool = True,
    ) -> None:
        """登记当前任务。上一个任务若还挂在取消表上，先摘掉，避免取消打到旧 id。"""
        self.release()
        self._task_id = task_id
        self._worker = worker
        self._cleanup = cleanup
        self._status_bar = status_bar
        self._board.register(task_id, self.cancel)
        self._board.track(
            task_id,
            name=name or task_id,
            cancellable=True,
            workspace_bound=workspace_bound,
            running=self.is_running,
            worker=worker,
        )

    def release(self, state: TaskState | None = None) -> None:
        """任务正常结束或失败后摘掉登记。不停止线程。"""
        task_id = self._task_id
        if task_id is not None:
            if state is not None:
                self._board.note_outcome(task_id, state)
            self._board.unregister(task_id)
            self._board.untrack(task_id)
        self._task_id = None
        self._worker = None
        self._cleanup = None

    def cancel(self, task_id: str) -> None:
        """先取消运行时令牌，再请求线程中断。停不下来时保留占用。"""
        worker = self._worker
        cleanup = self._cleanup
        status_bar = self._status_bar
        self._board.request_cancel(task_id)
        if worker is not None:
            if worker.isRunning():
                stopped = stop_qthread(
                    worker,
                    cooperative_ms=self._cooperative_ms,
                    terminate_wait_ms=self._terminate_wait_ms,
                    allow_terminate=self._allow_terminate,
                    runtime=self._board.runtime,
                    task_id=task_id,
                )
                if not stopped:
                    return
            if self._on_aborted is not None:
                self._on_aborted()
            worker.deleteLater()
        self.release(TaskState.CANCELLED)
        if cleanup is not None:
            try:
                cleanup()
            except Exception:  # noqa: BLE001, S110
                pass
        fail = getattr(status_bar, "fail_task", None)
        if callable(fail):
            fail(task_id, "已取消")


class BackgroundTaskBoard:
    """Qt Adapter：登记、取消、进度、结束都回写 TaskRuntime。"""

    def __init__(self) -> None:
        self._handlers: dict[str, Callable[[str], None]] = {}
        self._slots: dict[str, ExclusiveBackgroundTask] = {}
        self._active: dict[str, tuple[ActiveTask, Callable[[], bool]]] = {}
        self._workers: dict[str, QThread] = {}
        self._outcomes: dict[str, tuple[TaskState, str | None]] = {}
        self._seen_running: set[str] = set()
        self._context_getter: Callable[[], WorkspaceContext | None] | None = None
        self.runtime = TaskRuntime()
        """进程内任务运行时。界面登记表是它的 Qt Adapter。"""
        self.shutdown = ShutdownCoordinator(self.runtime)
        """关窗与切库共用的排空入口。"""

    def bind_workspace_context(self, getter: Callable[[], WorkspaceContext | None]) -> None:
        """登记任务时读取当前工作区身份。"""
        self._context_getter = getter

    def bind_workspace_session(self, session: WorkspaceTaskGate | None) -> None:
        """把工作区会话交给任务运行时，由会话决定能否启动新任务。"""
        self.runtime.bind_workspace_session(session)

    def _infer_outcome(self, task_id: str) -> tuple[TaskState, str | None]:
        recorded = self._outcomes.get(task_id)
        if recorded is not None:
            return recorded
        worker = self._workers.get(task_id)
        if isinstance(worker, TaskBoundMixin) and worker.task_outcome is not None:
            return worker.task_outcome, worker.task_error
        handle = self.runtime.handle_for(task_id)
        if handle is not None and handle.token.is_cancelled:
            return TaskState.CANCELLED, None
        snapshot_states = {item.task_id: item.state for item in self.runtime.snapshot()}
        if snapshot_states.get(task_id) is TaskState.CANCELLING:
            return TaskState.CANCELLED, None
        return TaskState.SUCCEEDED, None

    def _sync_runtime(self) -> None:
        """线程已经跑过又停了、但调用方还没摘除时，按真实结果写入终态。"""
        for task_id, (_task, running) in list(self._active.items()):
            if running():
                self._seen_running.add(task_id)
                continue
            if task_id in self._seen_running:
                state, error = self._infer_outcome(task_id)
                self.runtime.complete(task_id, state, error=error)
                self._seen_running.discard(task_id)

    def track(
        self,
        task_id: str,
        *,
        name: str,
        cancellable: bool,
        workspace_bound: bool,
        running: Callable[[], bool],
        worker: QThread | None = None,
    ) -> TaskHandle:
        """登记一项活跃任务。``running`` 在查询快照时再判断，避免状态漂移。"""
        self._active[task_id] = (
            ActiveTask(
                task_id=task_id,
                name=name,
                cancellable=cancellable,
                workspace_bound=workspace_bound,
            ),
            running,
        )
        workspace = None
        if workspace_bound and self._context_getter is not None:
            workspace = self._context_getter()
        handle = self.runtime.start_handle(
            name,
            workspace=workspace,
            cancellable=cancellable,
            binds_workspace=workspace_bound,
            task_id=task_id,
        )
        if worker is not None:
            self.bind_worker(task_id, worker)
        if running():
            self._seen_running.add(task_id)
        return handle

    def bind_worker(self, task_id: str, worker: QThread) -> None:
        """把已登记任务的上下文交给 Worker，并在结束时回写终态。"""
        self._workers[task_id] = worker
        context = self.runtime.context_for(task_id)
        bind = getattr(worker, "bind_task", None)
        if context is not None and callable(bind):
            bind(context, self.runtime)
        self._connect_worker_signals(task_id, worker)

    def attach_worker(
        self,
        worker: QThread,
        *,
        task_id: str,
        name: str,
        cancellable: bool = True,
        workspace_bound: bool = True,
    ) -> TaskHandle:
        """登记 Worker、绑定上下文，并在 ``finished`` 时写入真实终态。"""
        handle = self.track(
            task_id,
            name=name,
            cancellable=cancellable,
            workspace_bound=workspace_bound,
            running=worker.isRunning,
            worker=worker,
        )
        if task_id not in self._handlers and cancellable:
            self.register(task_id, lambda _task_id, current=worker: self._interrupt_worker(current, task_id))
        return handle

    def _interrupt_worker(self, worker: QThread, task_id: str) -> None:
        self.request_cancel(task_id)
        if worker.isRunning():
            worker.requestInterruption()

    def _connect_worker_signals(self, task_id: str, worker: QThread) -> None:
        failed = getattr(worker, "failed", None)
        if failed is not None:
            failed.connect(lambda message, tid=task_id: self.note_outcome(tid, TaskState.FAILED, error=str(message)))
        interrupted = getattr(worker, "interrupted", None)
        if interrupted is not None:
            interrupted.connect(lambda tid=task_id: self.note_outcome(tid, TaskState.CANCELLED))
        finished_ok = getattr(worker, "finished_ok", None)
        if finished_ok is not None:
            finished_ok.connect(lambda *_args, tid=task_id: self._note_success_if_active(tid))
        finished_with_result = getattr(worker, "finished_with_result", None)
        if finished_with_result is not None:
            finished_with_result.connect(
                lambda result, tid=task_id: self._note_result_signal(tid, result)
            )
        all_finished = getattr(worker, "all_finished", None)
        if all_finished is not None:
            all_finished.connect(lambda tid=task_id: self._note_success_if_active(tid))
        progress = getattr(worker, "progress", None)
        if progress is not None:
            progress.connect(lambda *args, tid=task_id: self._on_worker_progress(tid, args))
        finished = getattr(worker, "finished", None)
        if finished is not None:
            finished.connect(lambda tid=task_id, current=worker: self.complete_worker(tid, current))

    def _note_success_if_active(self, task_id: str) -> None:
        handle = self.runtime.handle_for(task_id)
        if handle is not None and handle.token.is_cancelled:
            self.note_outcome(task_id, TaskState.CANCELLED)
            return
        self.note_outcome(task_id, TaskState.SUCCEEDED)

    def _note_result_signal(self, task_id: str, result: object) -> None:
        cancelled = bool(getattr(result, "cancelled", False))
        if cancelled:
            self.note_outcome(task_id, TaskState.CANCELLED)
            return
        self._note_success_if_active(task_id)

    def _on_worker_progress(self, task_id: str, args: tuple[object, ...]) -> None:
        current = 0
        total = 0
        message = ""
        if len(args) >= 3 and isinstance(args[0], int) and isinstance(args[1], int):
            current = args[0]
            total = args[1]
            message = str(args[2])
        elif len(args) == 1:
            message = str(args[0])
        self.runtime.report_progress(task_id, current, total, message)

    def note_outcome(self, task_id: str, state: TaskState, *, error: str | None = None) -> None:
        """记录调用方观察到的终态，供随后 ``untrack`` 写入运行时。"""
        if state not in {TaskState.SUCCEEDED, TaskState.FAILED, TaskState.CANCELLED}:
            raise ValueError(f"不是终态: {state}")
        self._outcomes[task_id] = (state, error)

    def request_cancel(self, task_id: str) -> bool:
        """取消令牌，并请求已绑定线程中断。"""
        try:
            cancelled = self.runtime.request_cancel(task_id)
        except RuntimeError:
            return False
        worker = self._workers.get(task_id)
        if cancelled and worker is not None and worker.isRunning():
            worker.requestInterruption()
        return cancelled

    def complete_worker(self, task_id: str, worker: QThread | None = None) -> None:
        """Worker 线程结束后把真实终态写入运行时并摘除登记。"""
        if worker is not None and isinstance(worker, TaskBoundMixin) and worker.task_outcome is None:
            if worker.is_cancel_requested():
                worker.note_cancelled()
            else:
                state, error = self._infer_outcome(task_id)
                if state is TaskState.FAILED:
                    worker.note_failure(error or "失败")
                elif state is TaskState.CANCELLED:
                    worker.note_cancelled()
                else:
                    worker.note_success()
        self.untrack(task_id)

    def untrack(self, task_id: str, state: TaskState | None = None) -> None:
        """任务结束或失败后摘除登记，并按成功、失败、取消写入终态。"""
        self._active.pop(task_id, None)
        self._seen_running.discard(task_id)
        if state is not None:
            self.note_outcome(task_id, state)
        resolved, error = self._infer_outcome(task_id)
        self.runtime.complete(task_id, resolved, error=error)
        self._workers.pop(task_id, None)
        self._outcomes.pop(task_id, None)

    def snapshot(self) -> tuple[ActiveTask, ...]:
        """返回仍在运行的任务。已结束但尚未摘除的条目不会出现。"""
        self._sync_runtime()
        live = {item.task_id for item in self.runtime.snapshot()}
        return tuple(
            task
            for task, running in self._active.values()
            if task.task_id in live and running()
        )

    def workspace_tasks(self) -> tuple[ActiveTask, ...]:
        """仍在写当前工作区的任务。"""
        self._sync_runtime()
        context = self._context_getter() if self._context_getter is not None else None
        if context is None:
            blocked = {item.task_id for item in self.shutdown.blocking_tasks() if item.binds_workspace}
        else:
            blocked = {item.task_id for item in self.shutdown.blocking_tasks(context)}
        return tuple(
            task
            for task, running in self._active.values()
            if running() and task.task_id in blocked
        )

    def register(self, task_id: str, cancel: Callable[[str], None]) -> None:
        """``cancel`` 接收被取消的任务 id。"""
        self._handlers[task_id] = cancel

    def unregister(self, task_id: str) -> None:
        self._handlers.pop(task_id, None)
        self.untrack(task_id)

    def cancel(self, task_id: str) -> bool:
        """已登记则调用并返回 True。调用方据此决定是否再转发。"""
        handler = self._handlers.get(task_id)
        if handler is None:
            if task_id in self._workers or self.runtime.context_for(task_id) is not None:
                return self.request_cancel(task_id)
            return False
        self.request_cancel(task_id)
        handler(task_id)
        return True

    def install(
        self,
        name: str,
        *,
        cooperative_ms: int,
        terminate_wait_ms: int,
        on_aborted: Callable[[], None] | None = None,
        allow_terminate: bool = False,
    ) -> ExclusiveBackgroundTask:
        """安装互斥槽。同名再次安装返回已有槽，不改停止策略。"""
        existing = self._slots.get(name)
        if existing is not None:
            return existing
        slot = ExclusiveBackgroundTask(
            self,
            cooperative_ms=cooperative_ms,
            terminate_wait_ms=terminate_wait_ms,
            on_aborted=on_aborted,
            allow_terminate=allow_terminate,
        )
        self._slots[name] = slot
        return slot

    def slot(self, name: str) -> ExclusiveBackgroundTask | None:
        return self._slots.get(name)


def exclusive_slot(host: BackgroundTaskOwner, name: str) -> ExclusiveBackgroundTask | None:
    """从窗口取出已安装的互斥槽。"""
    found = host.background_tasks.slot(name)
    if isinstance(found, ExclusiveBackgroundTask):
        return found
    return None


def find_task_board(origin: QObject | None) -> BackgroundTaskBoard | None:
    """从控件、宿主或顶层窗口取出任务板。"""
    current: QObject | None = origin
    seen: set[int] = set()
    while current is not None and id(current) not in seen:
        seen.add(id(current))
        board = getattr(current, "background_tasks", None)
        if isinstance(board, BackgroundTaskBoard):
            return board
        window = getattr(current, "window", None)
        if callable(window):
            top = window()
            board = getattr(top, "background_tasks", None)
            if isinstance(board, BackgroundTaskBoard):
                return board
        parent = current.parent()
        current = parent
    return None


def _as_qobject(origin: object | None) -> QObject | None:
    """把宿主、页签或控件收成可查找任务板的 ``QObject``。"""
    if origin is None:
        return None
    if isinstance(origin, QObject):
        return origin
    widget = getattr(origin, "widget", None)
    if callable(widget):
        found = widget()
        if isinstance(found, QObject):
            return found
    return None


def attach_task_worker(
    origin: object | None,
    worker: QThread,
    *,
    name: str,
    cancellable: bool = True,
    workspace_bound: bool = True,
    task_id: str | None = None,
) -> str | None:
    """若能找到任务板，就把 Worker 接到 TaskRuntime。找不到时返回 ``None``。"""
    board = find_task_board(_as_qobject(origin))
    if board is None:
        return None
    assigned = task_id or f"{name}-{id(worker)}"
    board.attach_worker(
        worker,
        task_id=assigned,
        name=name,
        cancellable=cancellable,
        workspace_bound=workspace_bound,
    )
    return assigned
