"""状态栏「取消」的登记表，以及同一时刻只能跑一个的后台任务槽。

主窗口只把取消请求转给这里。导入、转 PDF、双层 PDF 在启动时把自己的停止方法登记进来。
活跃任务快照单独登记：关窗和切工作区据此判断还有谁在跑，不再逐个点名业务控制器。
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from typing import Protocol

from PySide6.QtCore import QThread

from fx.core.tasks.runtime import ShutdownCoordinator, TaskRuntime, TaskState, WorkspaceTaskGate
from fx.core.workspace.context import WorkspaceContext
from fx.ui.worker_lifecycle import stop_qthread

__all__ = [
    "ActiveTask",
    "BackgroundTaskBoard",
    "BackgroundTaskOwner",
    "ExclusiveBackgroundTask",
    "exclusive_slot",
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
        )

    def release(self) -> None:
        """任务正常结束或失败后摘掉登记。不停止线程。"""
        task_id = self._task_id
        if task_id is not None:
            self._board.unregister(task_id)
            self._board.untrack(task_id)
        self._task_id = None
        self._worker = None
        self._cleanup = None

    def cancel(self, task_id: str) -> None:
        """停掉线程、清临时文件，并把状态栏任务标成已取消。停不下来时保留占用。"""
        worker = self._worker
        cleanup = self._cleanup
        status_bar = self._status_bar
        if worker is not None and worker.isRunning():
            stopped = stop_qthread(
                worker,
                cooperative_ms=self._cooperative_ms,
                terminate_wait_ms=self._terminate_wait_ms,
                allow_terminate=self._allow_terminate,
            )
            if not stopped:
                return
            if self._on_aborted is not None:
                self._on_aborted()
            worker.deleteLater()
        self.release()
        if cleanup is not None:
            try:
                cleanup()
            except Exception:  # noqa: BLE001, S110
                pass
        fail = getattr(status_bar, "fail_task", None)
        if callable(fail):
            fail(task_id, "已取消")


class BackgroundTaskBoard:
    """按任务 id 查找取消方法。未登记的 id 留给批量生成等其它订阅方。"""

    def __init__(self) -> None:
        self._handlers: dict[str, Callable[[str], None]] = {}
        self._slots: dict[str, ExclusiveBackgroundTask] = {}
        self._active: dict[str, tuple[ActiveTask, Callable[[], bool]]] = {}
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

    def _sync_runtime(self) -> None:
        """线程已经跑过又停了、但调用方还没摘除时，把运行时标成结束。"""
        for task_id, (_task, running) in list(self._active.items()):
            if running():
                self._seen_running.add(task_id)
                continue
            if task_id in self._seen_running:
                self.runtime.finish(task_id, TaskState.SUCCEEDED)
                self._seen_running.discard(task_id)

    def track(
        self,
        task_id: str,
        *,
        name: str,
        cancellable: bool,
        workspace_bound: bool,
        running: Callable[[], bool],
    ) -> None:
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
        self.runtime.start(
            name,
            workspace=workspace,
            cancellable=cancellable,
            binds_workspace=workspace_bound,
            task_id=task_id,
        )
        if running():
            self._seen_running.add(task_id)

    def untrack(self, task_id: str) -> None:
        """任务结束或失败后摘除登记。"""
        self._active.pop(task_id, None)
        self._seen_running.discard(task_id)
        self.runtime.finish(task_id, TaskState.SUCCEEDED)

    def snapshot(self) -> tuple[ActiveTask, ...]:
        """返回仍在运行的任务。已结束但尚未摘除的条目不会出现。"""
        self._sync_runtime()
        return tuple(task for task, running in self._active.values() if running())

    def workspace_tasks(self) -> tuple[ActiveTask, ...]:
        """仍在写当前工作区的任务。"""
        self._sync_runtime()
        context = self._context_getter() if self._context_getter is not None else None
        if context is None:
            return tuple(task for task in self.snapshot() if task.workspace_bound)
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
            return False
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
