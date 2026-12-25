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


class TaskState(StrEnum):
    """任务状态。终态不可逆。"""

    PENDING = "pending"
    RUNNING = "running"
    CANCELLING = "cancelling"
    CANCELLED = "cancelled"
    SUCCEEDED = "succeeded"
    FAILED = "failed"


_TERMINAL = {TaskState.CANCELLED, TaskState.SUCCEEDED, TaskState.FAILED}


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


@dataclass
class _TaskRecord:
    snapshot_name: str
    state: TaskState
    token: CancellationToken
    workspace_id: str | None
    workspace_generation: int | None
    cancellable: bool
    binds_workspace: bool
    finished_once: bool = False


class TaskRuntime:
    """进程内任务登记表。界面通过快照观察，不在这里刷新控件。"""

    def __init__(self, workspace_session: WorkspaceTaskGate | None = None) -> None:
        self._lock = threading.Lock()
        self._tasks: dict[str, _TaskRecord] = {}
        self._workspace_session = workspace_session

    def bind_workspace_session(self, workspace_session: WorkspaceTaskGate | None) -> None:
        """绑定工作区会话。绑定后，workspace-scoped 任务须经会话准入。"""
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
        assigned = task_id or uuid.uuid4().hex
        token = CancellationToken()
        scoped = workspace is not None if binds_workspace is None else binds_workspace
        session = self._workspace_session
        if scoped and session is not None and not session.accepts_new_tasks():
            raise RuntimeError("工作区未处于打开状态，拒绝新任务")
        with self._lock:
            if assigned in self._tasks and self._tasks[assigned].state not in _TERMINAL:
                raise RuntimeError(f"任务仍在运行: {assigned}")
            self._tasks[assigned] = _TaskRecord(
                snapshot_name=name,
                state=TaskState.RUNNING,
                token=token,
                workspace_id=None if workspace is None else workspace.workspace_id,
                workspace_generation=None if workspace is None else workspace.generation,
                cancellable=cancellable,
                binds_workspace=scoped,
            )
        return assigned, token

    def request_cancel(self, task_id: str) -> bool:
        """向可取消任务发出取消请求。"""
        with self._lock:
            record = self._tasks.get(task_id)
            if record is None or record.state in _TERMINAL or not record.cancellable:
                return False
            record.state = TaskState.CANCELLING
            record.token.cancel()
            return True

    def finish(self, task_id: str, state: TaskState) -> None:
        """把任务标成终态。同一任务的完成只生效一次。"""
        if state not in _TERMINAL:
            raise ValueError(f"不是终态: {state}")
        with self._lock:
            record = self._tasks.get(task_id)
            if record is None or record.finished_once:
                return
            record.state = state
            record.finished_once = True

    def snapshot(self) -> tuple[TaskSnapshot, ...]:
        """返回尚未进入终态的任务。"""
        with self._lock:
            return tuple(
                TaskSnapshot(
                    task_id=task_id,
                    name=record.snapshot_name,
                    state=record.state,
                    workspace_id=record.workspace_id,
                    workspace_generation=record.workspace_generation,
                    cancellable=record.cancellable,
                    binds_workspace=record.binds_workspace,
                )
                for task_id, record in self._tasks.items()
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
        """任务仍绑定当前工作区代次时才允许写库。"""
        with self._lock:
            record = self._tasks.get(task_id)
            if record is None or record.state in _TERMINAL:
                return False
            return (
                record.workspace_id == workspace.workspace_id
                and record.workspace_generation == workspace.generation
            )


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
                self._runtime.request_cancel(task.task_id)
