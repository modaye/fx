"""不依赖 Qt 的任务登记、状态机和关窗协调。"""

from __future__ import annotations

import threading
import uuid
from dataclasses import dataclass
from enum import StrEnum
from typing import Protocol

from fx.core.tasks.cancellation import CancellationToken
from fx.core.workspace.context import WorkspaceContext


class WorkspaceTaskGate(Protocol):
    """工作区会话向任务运行时提供的新任务准入。"""

    def accepts_new_tasks(self) -> bool:
        """当前是否允许启动新的 workspace-scoped 任务。"""

    def acquire_task_lease(self, context: WorkspaceContext) -> bool:
        """在同一生命周期锁下检查打开态、工作区身份和代次，再登记任务租约。"""

    def release_task_lease(self) -> None:
        """任务结束后释放租约。"""

    def accepts(self, context: WorkspaceContext) -> bool:
        """任务携带的工作区身份是否仍属于这次打开。"""


class TaskState(StrEnum):
    """任务状态。终态不可逆。"""

    PENDING = "pending"
    RUNNING = "running"
    CANCELLING = "cancelling"
    CANCELLED = "cancelled"
    SUCCEEDED = "succeeded"
    FAILED = "failed"


_TERMINAL = {TaskState.CANCELLED, TaskState.SUCCEEDED, TaskState.FAILED}

_ALLOWED_TRANSITIONS: dict[TaskState, frozenset[TaskState]] = {
    TaskState.PENDING: frozenset({TaskState.RUNNING, TaskState.CANCELLED, TaskState.FAILED}),
    TaskState.RUNNING: frozenset(
        {TaskState.SUCCEEDED, TaskState.FAILED, TaskState.CANCELLING, TaskState.CANCELLED}
    ),
    TaskState.CANCELLING: frozenset({TaskState.CANCELLED, TaskState.FAILED}),
    TaskState.CANCELLED: frozenset(),
    TaskState.SUCCEEDED: frozenset(),
    TaskState.FAILED: frozenset(),
}


@dataclass(frozen=True, slots=True)
class TaskContext:
    """Worker 启动时领取的只读任务上下文。取消以 ``cancellation`` 为第一协议。"""

    task_id: str
    workspace_id: str | None
    workspace_generation: int | None
    cancellation: CancellationToken


@dataclass(frozen=True, slots=True)
class TaskResult:
    """一项任务的终态结果。同一任务只保留第一次完成。"""

    task_id: str
    state: TaskState
    value: object | None = None
    error: str | None = None


@dataclass(frozen=True, slots=True)
class TaskSnapshot:
    """一项任务的只读快照。"""

    task_id: str
    name: str
    state: TaskState
    workspace_id: str | None
    workspace_generation: int | None
    cancellable: bool
    binds_workspace: bool
    progress_current: int = 0
    progress_total: int = 0
    progress_message: str = ""


@dataclass
class _TaskRecord:
    snapshot_name: str
    state: TaskState
    token: CancellationToken
    workspace_id: str | None
    workspace_generation: int | None
    cancellable: bool
    binds_workspace: bool
    lease_gate: WorkspaceTaskGate | None = None
    finished_once: bool = False
    result: TaskResult | None = None
    progress_current: int = 0
    progress_total: int = 0
    progress_message: str = ""

    def context(self, task_id: str) -> TaskContext:
        return TaskContext(
            task_id=task_id,
            workspace_id=self.workspace_id,
            workspace_generation=self.workspace_generation,
            cancellation=self.token,
        )

    def snapshot(self, task_id: str) -> TaskSnapshot:
        return TaskSnapshot(
            task_id=task_id,
            name=self.snapshot_name,
            state=self.state,
            workspace_id=self.workspace_id,
            workspace_generation=self.workspace_generation,
            cancellable=self.cancellable,
            binds_workspace=self.binds_workspace,
            progress_current=self.progress_current,
            progress_total=self.progress_total,
            progress_message=self.progress_message,
        )


class TaskRegistry:
    """进程内任务登记表。只由 :class:`TaskRuntime` 在持锁时改写。"""

    def __init__(self) -> None:
        self._tasks: dict[str, _TaskRecord] = {}

    def get(self, task_id: str) -> _TaskRecord | None:
        return self._tasks.get(task_id)

    def put(self, task_id: str, record: _TaskRecord) -> None:
        self._tasks[task_id] = record

    def items(self) -> tuple[tuple[str, _TaskRecord], ...]:
        return tuple(self._tasks.items())


class TaskHandle:
    """调用方持有的任务把手：上下文、取消和完成都经运行时。"""

    def __init__(self, runtime: TaskRuntime, task_id: str, context: TaskContext) -> None:
        self._runtime = runtime
        self.task_id = task_id
        self.context = context

    @property
    def token(self) -> CancellationToken:
        return self.context.cancellation

    def cancel(self) -> bool:
        """请求取消。终态任务返回 ``False``。"""
        return self._runtime.request_cancel(self.task_id)

    def finish(
        self,
        state: TaskState,
        *,
        value: object | None = None,
        error: str | None = None,
    ) -> bool:
        """写入终态。同一任务只生效一次。"""
        return self._runtime.complete(self.task_id, state, value=value, error=error)

    def report_progress(self, current: int, total: int, message: str = "") -> None:
        """回写进度。终态后忽略。"""
        self._runtime.report_progress(self.task_id, current, total, message)


class TaskRuntime:
    """进程内任务登记表。界面通过快照观察，不在这里刷新控件。"""

    def __init__(self, workspace_session: WorkspaceTaskGate | None = None) -> None:
        self._lock = threading.Lock()
        self._registry = TaskRegistry()
        self._workspace_session = workspace_session

    def bind_workspace_session(self, workspace_session: WorkspaceTaskGate | None) -> None:
        """绑定工作区会话。绑定后，workspace-scoped 任务须经会话准入。"""
        with self._lock:
            self._workspace_session = workspace_session

    def start(
        self,
        name: str,
        *,
        workspace: WorkspaceContext | None = None,
        cancellable: bool = True,
        binds_workspace: bool | None = None,
        task_id: str | None = None,
    ) -> tuple[str, CancellationToken]:
        """登记并立即进入运行态。返回任务 id 与取消令牌。"""
        handle = self.start_handle(
            name,
            workspace=workspace,
            cancellable=cancellable,
            binds_workspace=binds_workspace,
            task_id=task_id,
        )
        return handle.task_id, handle.token

    def start_handle(
        self,
        name: str,
        *,
        workspace: WorkspaceContext | None = None,
        cancellable: bool = True,
        binds_workspace: bool | None = None,
        task_id: str | None = None,
    ) -> TaskHandle:
        """登记任务并返回把手。Worker 启动前应领取 ``handle.context``。"""
        assigned = task_id or uuid.uuid4().hex
        token = CancellationToken()
        scoped = workspace is not None if binds_workspace is None else binds_workspace
        with self._lock:
            session = self._workspace_session
        lease_gate: WorkspaceTaskGate | None = None
        record: _TaskRecord | None = None
        try:
            if scoped and session is not None:
                if workspace is None:
                    raise RuntimeError("工作区任务缺少工作区身份")
                acquire = getattr(session, "acquire_task_lease", None)
                if callable(acquire):
                    if not acquire(workspace):
                        raise RuntimeError("工作区未处于打开状态，拒绝新任务")
                    lease_gate = session
                else:
                    self._reject_mismatched_workspace(session, workspace)
                    if not session.accepts_new_tasks():
                        raise RuntimeError("工作区未处于打开状态，拒绝新任务")
            record = _TaskRecord(
                snapshot_name=name,
                state=TaskState.RUNNING,
                token=token,
                workspace_id=None if workspace is None else workspace.workspace_id,
                workspace_generation=None if workspace is None else workspace.generation,
                cancellable=cancellable,
                binds_workspace=scoped,
                lease_gate=lease_gate,
            )
            with self._lock:
                existing = self._registry.get(assigned)
                if existing is not None and existing.state not in _TERMINAL:
                    raise RuntimeError(f"任务仍在运行: {assigned}")
                self._registry.put(assigned, record)
                context = record.context(assigned)
        except BaseException:
            if record is not None:
                self._release_lease(record)
            elif lease_gate is not None:
                release = getattr(lease_gate, "release_task_lease", None)
                if callable(release):
                    release()
            raise
        return TaskHandle(self, assigned, context)

    def _reject_mismatched_workspace(
        self,
        session: WorkspaceTaskGate,
        workspace: WorkspaceContext | None,
    ) -> None:
        """workspace-scoped 任务的身份必须属于正在发放租约的会话。"""
        if workspace is None:
            raise RuntimeError("工作区任务缺少工作区身份")
        accepts = getattr(session, "accepts", None)
        if callable(accepts) and not accepts(workspace):
            raise RuntimeError("任务工作区身份与当前会话不一致")

    def context_for(self, task_id: str) -> TaskContext | None:
        """返回任务上下文。未知任务为 ``None``。"""
        with self._lock:
            record = self._registry.get(task_id)
            if record is None:
                return None
            return record.context(task_id)

    def handle_for(self, task_id: str) -> TaskHandle | None:
        """按 id 取把手。未知任务为 ``None``。"""
        context = self.context_for(task_id)
        if context is None:
            return None
        return TaskHandle(self, task_id, context)

    def request_cancel(self, task_id: str) -> bool:
        """向可取消任务发出取消请求。终态任务抛出，避免调用方误以为仍可取消。"""
        with self._lock:
            record = self._registry.get(task_id)
            if record is None:
                return False
            if record.state in _TERMINAL:
                raise RuntimeError(f"任务已进入终态: {task_id}")
            if not record.cancellable:
                return False
            if record.state is TaskState.CANCELLING:
                record.token.cancel()
                return True
            self._transition_unlocked(record, TaskState.CANCELLING)
            record.token.cancel()
            return True

    def report_progress(self, task_id: str, current: int, total: int, message: str = "") -> None:
        """记录进度。未知或已结束的任务忽略。"""
        with self._lock:
            record = self._registry.get(task_id)
            if record is None or record.state in _TERMINAL:
                return
            record.progress_current = current
            record.progress_total = total
            record.progress_message = message

    def finish(self, task_id: str, state: TaskState) -> None:
        """把任务标成终态。同一任务的完成只生效一次。"""
        self.complete(task_id, state)

    def complete(
        self,
        task_id: str,
        state: TaskState,
        *,
        value: object | None = None,
        error: str | None = None,
    ) -> bool:
        """写入终态结果。第一次完成返回 ``True``，重复完成返回 ``False``。"""
        if state not in _TERMINAL:
            raise ValueError(f"不是终态: {state}")
        with self._lock:
            record = self._registry.get(task_id)
            if record is None or record.finished_once:
                return False
            leased = record
            resolved = state
            if record.state is TaskState.CANCELLING and state is TaskState.SUCCEEDED:
                resolved = TaskState.CANCELLED
            self._transition_unlocked(record, resolved)
            record.finished_once = True
            record.result = TaskResult(task_id=task_id, state=resolved, value=value, error=error)
            leased = record
        self._release_lease(leased)
        return True

    def result_of(self, task_id: str) -> TaskResult | None:
        """返回已记录的终态结果。尚未完成时为 ``None``。"""
        with self._lock:
            record = self._registry.get(task_id)
            if record is None:
                return None
            return record.result

    def snapshot(self) -> tuple[TaskSnapshot, ...]:
        """返回尚未进入终态的任务。"""
        with self._lock:
            return tuple(
                record.snapshot(task_id)
                for task_id, record in self._registry.items()
                if record.state not in _TERMINAL
            )

    def workspace_tasks(self, workspace: WorkspaceContext) -> tuple[TaskSnapshot, ...]:
        """仍绑定到这一次工作区打开的任务。"""
        matched: list[TaskSnapshot] = []
        for item in self.snapshot():
            if not item.binds_workspace:
                continue
            if item.workspace_id is None:
                matched.append(item)
                continue
            if (
                item.workspace_id == workspace.workspace_id
                and item.workspace_generation == workspace.generation
            ):
                matched.append(item)
        return tuple(matched)

    def accepts_write(self, workspace: WorkspaceContext, task_id: str) -> bool:
        """任务仍绑定当前工作区代次、且未被取消时才允许写库。"""
        with self._lock:
            record = self._registry.get(task_id)
            if record is None or record.state in _TERMINAL:
                return False
            if record.state is TaskState.CANCELLING or record.token.is_cancelled:
                return False
            return (
                record.workspace_id == workspace.workspace_id
                and record.workspace_generation == workspace.generation
            )

    def _release_lease(self, record: _TaskRecord) -> None:
        """任务进入终态或登记失败时，把租约还给当初发给它的会话。"""
        gate = record.lease_gate
        if gate is None:
            return
        record.lease_gate = None
        release = getattr(gate, "release_task_lease", None)
        if callable(release):
            release()

    def _transition_unlocked(self, record: _TaskRecord, target: TaskState) -> None:
        allowed = _ALLOWED_TRANSITIONS.get(record.state, frozenset())
        if target not in allowed:
            raise RuntimeError(f"非法状态迁移: {record.state} -> {target}")
        record.state = target


class ShutdownCoordinator:
    """关窗与切工作区共用的排空入口。"""

    def __init__(self, runtime: TaskRuntime) -> None:
        self._runtime = runtime

    def blocking_tasks(self, workspace: WorkspaceContext | None = None) -> tuple[TaskSnapshot, ...]:
        """返回会阻止关闭或切换的任务。"""
        if workspace is None:
            return self._runtime.snapshot()
        return self._runtime.workspace_tasks(workspace)

    def request_cancel_all(self, tasks: tuple[TaskSnapshot, ...]) -> None:
        """对可取消任务发出取消请求。不可取消任务留给调用方等待。"""
        for task in tasks:
            if task.cancellable:
                try:
                    self._runtime.request_cancel(task.task_id)
                except RuntimeError:
                    continue
