"""QThread 停止工具。"""

from __future__ import annotations

from PySide6.QtCore import QThread

from fx.ui.worker_lifecycle import stop_qthread


class _InstantThread(QThread):
    def run(self) -> None:  # type: ignore[override]
        self.msleep(30_000)


def test_stop_idle_thread_returns_true(qtbot) -> None:  # noqa: ARG001
    t = _InstantThread()
    assert stop_qthread(t) is True


def test_stop_running_thread(qtbot) -> None:  # noqa: ARG001
    t = _InstantThread()
    t.start()
    assert t.isRunning()
    assert stop_qthread(t, cooperative_ms=0, terminate_wait_ms=3000) is True
    assert not t.isRunning()
