"""docx2pdf 编排：单线程排队、序号作废、代次校验与待重转调度。

用假 worker 与假宿主替代真实线程与界面，只验证控制器自己的时序与丢结果规则。
"""

from __future__ import annotations

from pathlib import Path

import pytest
from PySide6.QtCore import QObject, Signal

from fx.ui.tabs import docx_pdf_conversion
from fx.ui.tabs.docx_pdf_conversion import DocxPdfConversion


class _FakeWorker(QObject):
    progress = Signal(int, int, str)
    finished_ok = Signal(str)
    failed = Signal(str)
    finished = Signal()

    instances: list[_FakeWorker] = []

    def __init__(self, source_path: Path, pdf_path: Path, *, parent=None) -> None:  # noqa: ANN001
        super().__init__(parent)
        self.source_path = source_path
        self.pdf_path = pdf_path
        self.started = False
        self.running = False
        self.waited_for: int | None = None
        type(self).instances.append(self)

    def start(self) -> None:
        self.started = True
        self.running = True

    def isRunning(self) -> bool:  # noqa: N802
        return self.running

    def requestInterruption(self) -> None:  # noqa: N802
        """产品代码在 shutdown 时会请求中断；桩记下调用即可。"""
        self.interruption_requested = True

    def wait(self, msecs: int = 0) -> bool:  # noqa: N802
        self.running = False
        self.waited_for = msecs
        return True


class _Sink:
    def __init__(self, parent: QObject) -> None:
        self._parent = parent
        self.events: list[tuple] = []
        self.statuses: list[tuple[str, int]] = []
        self.accepts = True
        self.generation: int | None = None
        self.reruns = 0

    def conversion_parent(self) -> QObject:
        return self._parent

    def show_converting(self) -> None:
        self.events.append(("converting",))

    def emit_status(self, message: str, timeout_ms: int) -> None:
        self.statuses.append((message, timeout_ms))

    def active_external_generation(self) -> int | None:
        return self.generation

    def accepts_external_generation(self, generation: int | None) -> bool:
        self.events.append(("accepts", generation))
        return self.accepts

    def on_progress(self, message: str) -> None:
        self.events.append(("progress", message))

    def on_pdf_ready(self, pdf_path: Path, external_generation: int | None) -> None:
        self.events.append(("ready", pdf_path, external_generation))

    def on_pdf_failed(self, error: str) -> None:
        self.events.append(("failed", error))

    def rerun_conversion(self) -> None:
        self.reruns += 1


@pytest.fixture
def rig(qtbot, monkeypatch, tmp_path: Path):  # noqa: ANN001, ANN202
    _FakeWorker.instances = []
    monkeypatch.setattr(docx_pdf_conversion, "Docx2PdfWorker", _FakeWorker)
    parent = QObject()
    sink = _Sink(parent)
    controller = DocxPdfConversion(sink)
    return controller, sink, tmp_path / "in.docx"


def _only_worker() -> _FakeWorker:
    assert len(_FakeWorker.instances) == 1
    return _FakeWorker.instances[0]


def test_start_spawns_single_worker_with_temp_pdf_output(rig) -> None:  # noqa: ANN001
    controller, sink, docx = rig

    controller.start(docx)

    worker = _only_worker()
    assert worker.started
    assert worker.source_path == docx
    assert worker.pdf_path.suffix == ".pdf"
    assert worker.pdf_path.exists()
    assert worker.parent() is sink.conversion_parent()
    assert sink.events == [("converting",)]
    assert controller.sequence == 1
    worker.pdf_path.unlink()


def test_progress_ignored_after_invalidate(rig) -> None:  # noqa: ANN001
    controller, sink, docx = rig
    controller.start(docx)
    worker = _only_worker()

    worker.progress.emit(0, 0, "正在转换 Word → PDF…")
    controller.invalidate()
    worker.progress.emit(0, 0, "转换完成，正在写入…")

    assert sink.events == [("converting",), ("progress", "正在转换 Word → PDF…")]
    worker.pdf_path.unlink()


def test_ready_forwards_path_and_generation(rig) -> None:  # noqa: ANN001
    controller, sink, docx = rig
    sink.generation = 7
    controller.start(docx)
    worker = _only_worker()

    worker.finished_ok.emit(str(worker.pdf_path))

    assert sink.events[-2:] == [("accepts", 7), ("ready", worker.pdf_path, 7)]
    worker.pdf_path.unlink()


def test_ready_discards_file_when_generation_is_stale(rig) -> None:  # noqa: ANN001
    controller, sink, docx = rig
    controller.start(docx)
    worker = _only_worker()
    sink.accepts = False

    worker.finished_ok.emit(str(worker.pdf_path))

    assert all(event[0] != "ready" for event in sink.events)
    assert not worker.pdf_path.exists()


def test_ready_discards_file_after_invalidate(rig) -> None:  # noqa: ANN001
    controller, sink, docx = rig
    controller.start(docx)
    worker = _only_worker()
    controller.invalidate()

    worker.finished_ok.emit(str(worker.pdf_path))

    assert all(event[0] != "ready" for event in sink.events)
    assert not worker.pdf_path.exists()


def test_failure_forwarded_only_while_current(rig) -> None:  # noqa: ANN001
    controller, sink, docx = rig
    controller.start(docx)
    worker = _only_worker()

    worker.failed.emit("boom")
    controller.invalidate()
    worker.failed.emit("late")

    assert ("failed", "boom") in sink.events
    assert ("failed", "late") not in sink.events
    worker.pdf_path.unlink()


def test_running_worker_defers_next_request_to_rerun(rig, qtbot) -> None:  # noqa: ANN001
    controller, sink, docx = rig
    controller.start(docx)
    worker = _only_worker()

    controller.start(docx)

    assert len(_FakeWorker.instances) == 1
    assert sink.statuses == [("上次 Word 转 PDF 尚未结束，已排队等待…", 3500)]
    assert controller.sequence == 2

    worker.finished.emit()
    qtbot.wait(50)

    assert sink.reruns == 1
    worker.pdf_path.unlink()


def test_finished_without_pending_does_not_rerun(rig, qtbot) -> None:  # noqa: ANN001
    controller, sink, docx = rig
    controller.start(docx)
    worker = _only_worker()

    worker.finished.emit()
    qtbot.wait(50)

    assert sink.reruns == 0
    worker.pdf_path.unlink()


def test_shutdown_stops_worker_and_invalidates(rig) -> None:  # noqa: ANN001
    controller, sink, docx = rig
    controller.start(docx)
    worker = _only_worker()

    controller.shutdown()

    assert worker.signalsBlocked()
    assert not worker.isRunning()
    assert worker.waited_for == 300_000
    assert controller.sequence == 2

    worker.finished_ok.emit(str(worker.pdf_path))
    assert all(event[0] != "ready" for event in sink.events)
    controller.shutdown()
    worker.pdf_path.unlink(missing_ok=True)
