"""后台 QThread 的协作中断、强制终止与销毁交接。"""

from __future__ import annotations

from collections.abc import Iterable

from PySide6.QtCore import QThread

from fx.core.tasks.runtime import TaskRuntime


def _cancel_bound_runtime(
    worker: QThread | None,
    runtime: TaskRuntime | None,
    task_id: str | None,
) -> None:
    """优先用调用方传入的运行时；否则从已绑定 Worker 取出上下文。"""
    bound_runtime = runtime
    bound_id = task_id
    if (bound_runtime is None or bound_id is None) and worker is not None:
        context = getattr(worker, "task_context", None)
        worker_runtime = getattr(worker, "_fx_task_runtime", None)
        if bound_runtime is None and isinstance(worker_runtime, TaskRuntime):
            bound_runtime = worker_runtime
        if bound_id is None and context is not None:
            bound_id = getattr(context, "task_id", None)
    if bound_runtime is None or bound_id is None:
        return
    try:
        bound_runtime.request_cancel(bound_id)
    except RuntimeError:
        pass


def stop_qthread(
    worker: QThread | None,
    *,
    cooperative_ms: int = 400,
    terminate_wait_ms: int = 5000,
    allow_terminate: bool = False,
    runtime: TaskRuntime | None = None,
    task_id: str | None = None,
) -> bool:
    """
    停止后台线程：先走 TaskRuntime 取消令牌，再由 Adapter 请求线程中断。

    新路径默认只协作取消。``allow_terminate=True`` 只留给无法协作的遗留入口；
    ``allow_terminate=False`` 时只协作等待，避免强杀正在写库或走 COM 的线程。

    Returns:
        线程是否已不在运行（含原本未运行）。
    """
    _cancel_bound_runtime(worker, runtime, task_id)
    if worker is None:
        return True
    if not worker.isRunning():
        return True
    worker.requestInterruption()
    if cooperative_ms > 0 and worker.wait(cooperative_ms):
        return True
    if not allow_terminate:
        return not worker.isRunning()
    worker.terminate()
    return worker.wait(terminate_wait_ms)


def release_qthread(
    worker: QThread | None,
    *,
    wait_ms: int = 5000,
    disconnect: Iterable[object] = (),
    runtime: TaskRuntime | None = None,
    task_id: str | None = None,
) -> None:
    """
    停掉页签持有的线程。等不到结束时摘掉父对象，等 ``finished`` 再删。

    仍在运行的 ``QThread`` 不能 ``deleteLater``，否则会报
    ``Destroyed while thread is still running``。
    """
    if worker is None:
        return
    for signal in disconnect:
        try:
            signal.disconnect()  # type: ignore[attr-defined]
        except (RuntimeError, TypeError):
            pass
    _cancel_bound_runtime(worker, runtime, task_id)
    if worker.isRunning():
        worker.requestInterruption()
        if not worker.wait(wait_ms):
            worker.setParent(None)
            worker.finished.connect(worker.deleteLater)
            return
    worker.deleteLater()


__all__ = ["release_qthread", "stop_qthread"]
