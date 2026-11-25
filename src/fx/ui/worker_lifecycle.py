"""后台 QThread 的协作中断与强制终止。"""

from __future__ import annotations

from PySide6.QtCore import QThread


def stop_qthread(
    worker: QThread | None,
    *,
    cooperative_ms: int = 400,
    terminate_wait_ms: int = 5000,
) -> bool:
    """
    停止后台线程：先 ``requestInterruption()`` 短暂等待，仍未结束则 ``terminate()``。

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
    worker.terminate()
    return worker.wait(terminate_wait_ms)


__all__ = ["stop_qthread"]
