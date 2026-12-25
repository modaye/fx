"""把 TaskContext / CancellationToken 接到 QThread Worker。

Worker 以令牌为第一取消协议；Qt ``requestInterruption()`` 只作为 Adapter 同步手段。
未绑定上下文时回落到中断标志，便于单测直接构造线程。
"""

from __future__ import annotations

from collections.abc import Callable

from fx.core.tasks.runtime import TaskContext, TaskRuntime, TaskState
from fx.core.vfs.spec import VirtualFsError


def request_worker_cancel(worker: object) -> None:
    """取消后台 Worker。有 TaskBoundMixin 时先走令牌，否则回落到 Qt 中断。"""
    cancel = getattr(worker, "request_task_cancel", None)
    if callable(cancel):
        cancel()
        return
    interrupt = getattr(worker, "requestInterruption", None)
    if callable(interrupt):
        interrupt()


class TaskBoundMixin:
    """后台 Worker 混入：领取上下文、检查令牌、报告真实终态。"""

    def bind_task(self, context: TaskContext, runtime: TaskRuntime | None = None) -> None:
        """启动前领取任务上下文。可重复绑定同一任务。"""
        self._fx_task_context = context
        self._fx_task_runtime = runtime
        self._fx_task_outcome: TaskState | None = getattr(self, "_fx_task_outcome", None)
        self._fx_task_error: str | None = getattr(self, "_fx_task_error", None)

    @property
    def task_context(self) -> TaskContext | None:
        """已领取的上下文。尚未绑定为 ``None``。"""
        return getattr(self, "_fx_task_context", None)

    @property
    def task_outcome(self) -> TaskState | None:
        """Worker 自己报告的终态。尚未报告为 ``None``。"""
        return getattr(self, "_fx_task_outcome", None)

    @property
    def task_error(self) -> str | None:
        """失败说明。非失败终态为 ``None``。"""
        return getattr(self, "_fx_task_error", None)

    def is_cancel_requested(self) -> bool:
        """令牌优先；未绑定上下文时才看 Qt 中断标志。"""
        context = self.task_context
        if context is not None and context.cancellation.is_cancelled:
            return True
        checker = getattr(self, "isInterruptionRequested", None)
        return bool(checker()) if callable(checker) else False

    def raise_if_cancelled(self) -> None:
        """已取消时抛出 ``InterruptedError``。"""
        if self.is_cancel_requested():
            raise InterruptedError("任务已取消")

    def request_task_cancel(self) -> None:
        """先取消 TaskRuntime 令牌，再请求 Qt 线程中断。"""
        runtime = getattr(self, "_fx_task_runtime", None)
        context = self.task_context
        if runtime is not None and context is not None:
            try:
                runtime.request_cancel(context.task_id)
            except RuntimeError:
                pass
        elif context is not None:
            context.cancellation.cancel()
        interrupt = getattr(self, "requestInterruption", None)
        if callable(interrupt):
            interrupt()

    def note_success(self, value: object | None = None) -> None:
        """记录成功。取消已发出时改记取消，避免把作废结果写成成功。"""
        if self.is_cancel_requested():
            self.note_cancelled()
            return
        self._fx_task_outcome = TaskState.SUCCEEDED
        self._fx_task_error = None
        self._complete_runtime(TaskState.SUCCEEDED, value=value)

    def note_failure(self, error: str) -> None:
        """记录失败。已取消则记取消。"""
        if self.is_cancel_requested():
            self.note_cancelled()
            return
        self._fx_task_outcome = TaskState.FAILED
        self._fx_task_error = error
        self._complete_runtime(TaskState.FAILED, error=error)

    def note_cancelled(self) -> None:
        """记录取消终态。"""
        self._fx_task_outcome = TaskState.CANCELLED
        self._fx_task_error = None
        self._complete_runtime(TaskState.CANCELLED)

    def report_progress(self, current: int, total: int, message: str = "") -> None:
        """把进度回写 TaskRuntime。未绑定时忽略。"""
        runtime = getattr(self, "_fx_task_runtime", None)
        context = self.task_context
        if runtime is None or context is None:
            return
        runtime.report_progress(context.task_id, current, total, message)

    def guarded_vfs_open(self, vfs_open: dict[str, object] | None) -> dict[str, object]:
        """包装写守卫：取消后的任务不得再提交结果。"""
        kwargs = dict(vfs_open or {})
        original = kwargs.get("write_guard")
        original_guard = original if callable(original) else None

        def _guard() -> None:
            if self.is_cancel_requested():
                raise VirtualFsError("任务已取消，拒绝提交结果")
            runtime = getattr(self, "_fx_task_runtime", None)
            context = self.task_context
            if (
                runtime is not None
                and context is not None
                and context.workspace_id is not None
                and context.workspace_generation is not None
            ):
                from pathlib import Path

                from fx.core.workspace.context import WorkspaceContext

                root = getattr(self, "_root", None) or getattr(self, "_workspace_root", None)
                root_path = root if isinstance(root, Path) else Path(".")
                workspace = WorkspaceContext(
                    context.workspace_id,
                    context.workspace_generation,
                    root_path,
                )
                if not runtime.accepts_write(workspace, context.task_id):
                    raise VirtualFsError("任务已取消，拒绝提交结果")
            if original_guard is not None:
                original_guard()

        kwargs["write_guard"] = _guard
        return kwargs

    def cancel_check(self) -> Callable[[], bool]:
        """供领域循环使用的取消探测。"""
        return self.is_cancel_requested

    def _complete_runtime(
        self,
        state: TaskState,
        *,
        value: object | None = None,
        error: str | None = None,
    ) -> None:
        runtime = getattr(self, "_fx_task_runtime", None)
        context = self.task_context
        if runtime is None or context is None:
            return
        runtime.complete(context.task_id, state, value=value, error=error)


__all__ = ["TaskBoundMixin", "request_worker_cancel"]
