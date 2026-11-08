"""工作表预览加载编排器：抢占、作废过期结果、把半表与整表交回表格页。

用假 Worker 替掉真正的解析线程（避免 offscreen 测试里跑 pandas 与模态框），
只验证「序号 + 外部代次」这套作废规则与界面切换。
"""

from __future__ import annotations

from typing import Any

import pytest

from fx.ui.tabs import spreadsheet_preview_load as plc
from fx.ui.tabs.spreadsheet_preview_load import PreviewLoadSink, SpreadsheetPreviewLoader
from fx.ui.tabs.spreadsheet_tab import SpreadsheetTab


class _StubSignal:
    def __init__(self) -> None:
        self._handlers: list[Any] = []

    def connect(self, handler: Any) -> None:
        self._handlers.append(handler)

    def emit(self, *args: Any) -> None:
        for handler in self._handlers:
            handler(*args)


class _FakeWorker:
    """替代 :class:`SpreadsheetPreviewLoadWorker`，由测试决定何时交出结果。"""

    def __init__(
        self,
        raw: bytes,
        *,
        file_name: str,
        sheet_name: str,
        file_format: str,
        parent: Any = None,
    ) -> None:
        self.raw = raw
        self.file_name = file_name
        self.sheet_name = sheet_name
        self.file_format = file_format
        self.source_sha256 = f"sha-{file_name}-{sheet_name}"
        self.preview_ready = _StubSignal()
        self.finished_ok = _StubSignal()
        self.failed = _StubSignal()
        self.finished = _StubSignal()
        self.started = False
        self.interruption_requested = False

    def start(self) -> None:
        self.started = True

    def isRunning(self) -> bool:  # noqa: N802
        return True

    def requestInterruption(self) -> None:  # noqa: N802
        self.interruption_requested = True

    def wait(self, _ms: int) -> bool:  # noqa: N802
        return True


class _FakeSheet:
    """实现 :class:`PreviewLoadSink` 的表格页替身。"""

    def __init__(self, current_generation: int | None = None) -> None:
        self.file_name = "报表.xlsx"
        self.file_format = ".xlsx"
        self.raw_bytes = b"v1"
        self.current_generation = current_generation
        self.bound: list[tuple[str, bool, str]] = []
        self.statuses: list[tuple[str, int]] = []
        self.busy_shown = 0
        self.content_shown = 0

    def anchor(self) -> Any:
        return None

    def emit_status(self, message: str, timeout_ms: int) -> None:
        self.statuses.append((message, timeout_ms))

    def show_busy(self) -> None:
        self.busy_shown += 1

    def show_content(self) -> None:
        self.content_shown += 1

    def bind_preview(self, df: object, sheet_name: str, *, complete: bool, source_sha256: str) -> None:
        self.bound.append((sheet_name, complete, source_sha256))

    def accepts_external_generation(self, generation: int | None) -> bool:
        return generation is None or generation == self.current_generation


@pytest.fixture
def workers(monkeypatch) -> list[_FakeWorker]:  # noqa: ANN001
    created: list[_FakeWorker] = []
    original = _FakeWorker

    def _spawn(*args: Any, **kwargs: Any) -> _FakeWorker:
        worker = original(*args, **kwargs)
        created.append(worker)
        return worker

    monkeypatch.setattr(plc, "SpreadsheetPreviewLoadWorker", _spawn)
    return created


def _start_and_spawn(loader: SpreadsheetPreviewLoader, qtbot, sheet_name: str = "甲表", **kwargs: Any):
    loader.start(sheet_name, **kwargs)
    qtbot.wait(20)
    return loader


def test_spreadsheet_tab_satisfies_preview_load_sink() -> None:
    missing = [name for name in PreviewLoadSink.__protocol_attrs__ if not hasattr(SpreadsheetTab, name)]
    assert missing == []


def test_start_snapshots_bytes_and_binds_complete_table(workers, qtbot) -> None:  # noqa: ANN001
    sheet = _FakeSheet()
    loader = SpreadsheetPreviewLoader(sheet)
    sheet.raw_bytes = b"first"
    _start_and_spawn(loader, qtbot)
    sheet.raw_bytes = b"changed-after-queue"
    assert len(workers) == 1
    assert workers[0].raw == b"first"
    assert workers[0].started

    workers[0].finished_ok.emit(object())
    assert sheet.bound == [("甲表", True, "sha-报表.xlsx-甲表")]
    assert sheet.statuses[0][0].startswith("已加载:")
    assert sheet.content_shown == 1


def test_preview_ready_binds_partial_rows_without_sha(workers, qtbot) -> None:  # noqa: ANN001
    sheet = _FakeSheet()
    loader = SpreadsheetPreviewLoader(sheet)
    _start_and_spawn(loader, qtbot)
    workers[0].preview_ready.emit(object())
    assert sheet.bound == [("甲表", False, "")]
    assert "其余仍在加载" in sheet.statuses[0][0]
    assert sheet.busy_shown == 1


def test_stale_sequence_result_is_dropped(workers, qtbot) -> None:  # noqa: ANN001
    sheet = _FakeSheet()
    loader = SpreadsheetPreviewLoader(sheet)
    _start_and_spawn(loader, qtbot)
    stale = workers[0]
    _start_and_spawn(loader, qtbot, "乙表")
    assert stale.interruption_requested
    stale.finished_ok.emit(object())
    assert sheet.bound == []

    workers[1].finished_ok.emit(object())
    assert sheet.bound == [("乙表", True, "sha-报表.xlsx-乙表")]


def test_outdated_external_generation_is_dropped(workers, qtbot) -> None:  # noqa: ANN001
    sheet = _FakeSheet(current_generation=7)
    loader = SpreadsheetPreviewLoader(sheet)
    _start_and_spawn(loader, qtbot, external_generation=6)
    workers[0].finished_ok.emit(object())
    assert sheet.bound == []
    assert sheet.content_shown == 0

    _start_and_spawn(loader, qtbot, external_generation=7)
    workers[1].finished_ok.emit(object())
    assert sheet.bound == [("甲表", True, "sha-报表.xlsx-甲表")]


def test_failure_shows_warning_and_returns_to_content(workers, qtbot, monkeypatch) -> None:  # noqa: ANN001
    boxes: list[tuple[str, str]] = []
    monkeypatch.setattr(
        plc.QMessageBox,
        "warning",
        staticmethod(lambda parent, title, text: boxes.append((title, text))),
    )
    sheet = _FakeSheet()
    loader = SpreadsheetPreviewLoader(sheet)
    _start_and_spawn(loader, qtbot)
    workers[0].failed.emit("解析炸了")
    assert boxes and boxes[0][0] == "加载失败"
    assert "解析炸了" in boxes[0][1]
    assert sheet.content_shown == 1


def test_bind_failure_is_reported_as_load_error(workers, qtbot, monkeypatch) -> None:  # noqa: ANN001
    boxes: list[tuple[str, str]] = []
    monkeypatch.setattr(
        plc.QMessageBox,
        "warning",
        staticmethod(lambda parent, title, text: boxes.append((title, text))),
    )
    sheet = _FakeSheet()

    def _boom(*_args: Any, **_kwargs: Any) -> None:
        raise RuntimeError("模型绑不上")

    sheet.bind_preview = _boom  # type: ignore[method-assign]
    loader = SpreadsheetPreviewLoader(sheet)
    _start_and_spawn(loader, qtbot)
    workers[0].finished_ok.emit(object())
    assert boxes and "模型绑不上" in boxes[0][1]
    assert sheet.content_shown == 1


def test_shutdown_drops_queued_load(workers, qtbot) -> None:  # noqa: ANN001
    sheet = _FakeSheet()
    loader = SpreadsheetPreviewLoader(sheet)
    loader.start("甲表")
    loader.shutdown()
    qtbot.wait(20)
    assert workers == []
