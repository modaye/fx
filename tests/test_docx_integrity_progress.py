"""Word 校验任务上报：任务号登记、记录归类与汇总文案（用桩状态栏/信号总线，不建 Qt 控件）。"""

from __future__ import annotations

from fx.features.document_ops.infrastructure.docx_integrity import DocxIntegrityTaskResult
from fx.ui.docx_integrity_progress import DocxIntegrityProgress


class _Emitter:
    def __init__(self) -> None:
        self.calls: list[tuple[object, ...]] = []

    def emit(self, *args: object) -> None:
        self.calls.append(args)


class _Signals:
    def __init__(self) -> None:
        self.generation_task_started = _Emitter()
        self.generation_task_progress = _Emitter()
        self.generation_task_finished = _Emitter()


class _Record:
    def __init__(self) -> None:
        self.task_kind = ""


class _TaskCenter:
    def __init__(self, record: _Record | None) -> None:
        self._record = record
        self.asked: list[str] = []

    def get_record(self, task_id: str) -> _Record | None:
        self.asked.append(task_id)
        return self._record


class _StatusBar:
    def __init__(self) -> None:
        self.started: list[tuple[str, str, int, int, str]] = []
        self.updated: list[tuple[str, int, int, str]] = []
        self.finished: list[tuple[str, str, int, int]] = []

    def start_task(
        self, task_id: str, title: str, total: int = 0, current: int = 0, status_text: str = ""
    ) -> None:
        self.started.append((task_id, title, total, current, status_text))

    def update_task(
        self,
        task_id: str,
        *,
        current: int | None = None,
        total: int | None = None,
        status_text: str | None = None,
        state: str | None = None,
    ) -> None:
        del state
        self.updated.append((task_id, current, total, status_text))

    def finish_task(
        self, task_id: str, status_text: str = "已完成", current: int | None = None, total: int | None = None
    ) -> None:
        self.finished.append((task_id, status_text, current, total))


def _sink(
    center: _TaskCenter | None = None,
) -> tuple[DocxIntegrityProgress, _StatusBar, _Signals, _TaskCenter]:
    bar = _StatusBar()
    signals = _Signals()
    center = center or _TaskCenter(_Record())
    return DocxIntegrityProgress(status_bar=bar, signals=signals, task_center=center), bar, signals, center


def _result(*, ok: int, bad: int, processed: int, total: int, cancelled: bool) -> DocxIntegrityTaskResult:
    return DocxIntegrityTaskResult(
        "合同/", total=total, processed=processed, ok_count=ok, bad_count=bad, cancelled=cancelled
    )


class TestStart:
    def test_registers_status_bar_task_and_emits_label(self) -> None:
        sink, bar, signals, _ = _sink()
        task_id = sink.start(folder_label="合同/", total=7)
        assert task_id
        assert bar.started == [(task_id, "Word 文件校验", 7, 0, "准备…")]
        assert signals.generation_task_started.calls == [(task_id, "Word 文件校验", "合同/", 7)]

    def test_tags_record_as_docx_integrity(self) -> None:
        rec = _Record()
        sink, _, _, center = _sink(_TaskCenter(rec))
        task_id = sink.start(folder_label="d", total=1)
        assert rec.task_kind == "docx_integrity"
        assert center.asked == [task_id]

    def test_tolerates_missing_record(self) -> None:
        sink, _, _, _ = _sink(_TaskCenter(None))
        assert sink.start(folder_label="d", total=0)


class TestReportAndComplete:
    def test_progress_forwards_both_channels(self) -> None:
        sink, bar, signals, _ = _sink()
        sink.report("t1", 3, 9, "C:/a.docx")
        assert bar.updated == [("t1", 3, 9, "C:/a.docx")]
        assert signals.generation_task_progress.calls == [("t1", 3, 9, "C:/a.docx")]

    def test_summary_counts(self) -> None:
        sink, bar, signals, _ = _sink()
        sink.complete("t1", _result(ok=4, bad=1, processed=5, total=5, cancelled=False))
        assert bar.finished == [("t1", "完好 4，损坏或无法打开 1", 5, 5)]
        assert [c[0] for c in signals.generation_task_finished.calls] == ["t1"]

    def test_cancelled_summary_prefix(self) -> None:
        sink, bar, _, _ = _sink()
        sink.complete("t2", _result(ok=1, bad=0, processed=2, total=8, cancelled=True))
        assert bar.finished == [("t2", "已取消 — 完好 1，损坏或无法打开 0", 2, 8)]
