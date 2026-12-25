"""后台 QThread 的协作中断、强制终止与销毁交接。"""

from __future__ import annotations

from collections.abc import Iterable

from PySide6.QtCore import QThread


def stop_qthread(
    worker: QThread | None,
    *,
    cooperative_ms: int = 400,
    terminate_wait_ms: int = 5000,
    allow_terminate: bool = False,
) -> bool:
    """
    停止后台线程：先 ``requestInterruption()`` 短暂等待。

    新路径默认只协作取消。``allow_terminate=True`` 只留给无法协作的遗留入口；
    ``allow_terminate=False`` 时只协作等待，避免强杀正在写库或走 COM 的线程。

    Returns:
        线程是否已不在运行（含原本未运行）。
    """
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
    if worker.isRunning():
        worker.requestInterruption()
        if not worker.wait(wait_ms):
            worker.setParent(None)
            worker.finished.connect(worker.deleteLater)
            return
    worker.deleteLater()


__all__ = ["release_qthread", "stop_qthread"]
