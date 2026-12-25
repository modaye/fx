"""证件任务关窗停止与进度框取消。"""

from __future__ import annotations

from PySide6.QtCore import QThread, Signal
from PySide6.QtWidgets import QWidget

from fx.features.certificates.presentation.info_extract_ui import CertInfoExtractController
from fx.features.certificates.presentation.scan_ui import CertScanController
from fx.ui.generation_task_center import GenerationTaskCenter
from fx.ui.signals import AppSignals


class _HoldUntilInterrupted(QThread):
    """模拟仍在跑的证件线程：收到中断后才结束。"""

    progress = Signal(int, int, str)
    finished_with_result = Signal(object)
    failed = Signal(str)

    def __init__(self, *_args, parent=None, **_kwargs) -> None:  # noqa: ANN002, ANN003
        super().__init__(parent)
        self.interrupted = False

    def run(self) -> None:  # type: ignore[override]
        while not self.isInterruptionRequested():
            self.msleep(20)
        self.interrupted = True


class _StubStatusBar:
    def start_task(self, *args, **kwargs) -> None:  # noqa: ANN002, ANN003
        return None

    def update_task(self, *args, **kwargs) -> None:  # noqa: ANN002, ANN003
        return None

    def finish_task(self, *args, **kwargs) -> None:  # noqa: ANN002, ANN003
        return None

    def fail_task(self, *args, **kwargs) -> None:  # noqa: ANN002, ANN003
        return None


def _scan_controller() -> CertScanController:
    return CertScanController(
        status_bar=_StubStatusBar(),  # type: ignore[arg-type]
        signals=AppSignals(),
        task_center=GenerationTaskCenter(),
        run_rules_provider=lambda: None,
    )


def _extract_controller() -> CertInfoExtractController:
    return CertInfoExtractController(
        status_bar=_StubStatusBar(),  # type: ignore[arg-type]
        signals=AppSignals(),
        task_center=GenerationTaskCenter(),
        profiles_provider=lambda: None,
    )


def test_cert_controllers_expose_shutdown_stop() -> None:
    assert callable(CertScanController.stop_for_shutdown)
    assert callable(CertInfoExtractController.stop_for_shutdown)


def test_cert_scan_shutdown_interrupts_running_worker(qtbot) -> None:  # noqa: ARG001
    controller = _scan_controller()
    worker = _HoldUntilInterrupted()
    controller._worker = worker  # noqa: SLF001
    worker.start()
    qtbot.waitUntil(worker.isRunning, timeout=2000)

    assert controller.stop_for_shutdown(cooperative_ms=3000) is True
    assert worker.interrupted is True
    assert not worker.isRunning()


def test_cert_extract_shutdown_interrupts_running_worker(qtbot) -> None:  # noqa: ARG001
    controller = _extract_controller()
    worker = _HoldUntilInterrupted()
    controller._worker = worker  # noqa: SLF001
    worker.start()
    qtbot.waitUntil(worker.isRunning, timeout=2000)

    assert controller.stop_for_shutdown(cooperative_ms=3000) is True
    assert worker.interrupted is True
    assert not worker.isRunning()


def test_cert_scan_workspace_dialog_cancel_interrupts_worker(qtbot, tmp_path, monkeypatch) -> None:  # noqa: ARG001
    controller = _scan_controller()
    parent = QWidget()
    qtbot.addWidget(parent)
    created: list[_HoldUntilInterrupted] = []

    def _fake_worker(*_args, **kwargs):  # noqa: ANN002, ANN003
        worker = _HoldUntilInterrupted(parent=kwargs.get("parent"))
        created.append(worker)
        return worker

    monkeypatch.setattr("fx.features.certificates.presentation.scan_ui.CertScanWorker", _fake_worker)
    monkeypatch.setattr(controller, "_run_rules_provider", lambda: None)

    started = controller.start(
        parent=parent,
        workspace_root=tmp_path,
        folder_id="root",
        folder_label="根目录",
        include_docx_images=False,
    )
    assert started is True
    worker = created[0]
    qtbot.waitUntil(worker.isRunning, timeout=2000)
    dialog = controller._dialog  # noqa: SLF001
    assert dialog is not None
    dialog.canceled.emit()
    qtbot.waitUntil(worker.isInterruptionRequested, timeout=2000)
    assert controller.stop_for_shutdown(cooperative_ms=3000) is True
