"""后台执行 Word 正文比较，可选写出标记稿。"""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path

from PySide6.QtCore import QObject, QThread, Signal

from fx.features.document_ops.application.api import (
    WordCompareResult,
    WordPreview,
    build_embedded_preview,
    compare_docx_paths,
    export_marked_docx,
)
from fx.presentation.adapters.qt_task_worker import TaskBoundMixin


@dataclass(frozen=True, slots=True)
class WordCompareJobResult:
    """比较线程成功结果。"""

    report: WordCompareResult
    marked_path: Path | None
    unbound_count: int
    preview: WordPreview | None
    preview_error: str | None


class WordCompareWorker(QThread, TaskBoundMixin):
    """在子线程比较两份本机 DOCX，避免卡住菜单与对话框。"""

    progress = Signal(str)
    finished_ok = Signal(object)
    failed = Signal(str)

    def __init__(
        self,
        left: Path,
        right: Path,
        *,
        marked_output: Path | None = None,
        parent: QObject | None = None,
    ) -> None:
        super().__init__(parent)
        self._left = left
        self._right = right
        self._marked_output = marked_output

    def run(self) -> None:  # type: ignore[override]
        try:
            self.progress.emit("正在比较正文…")
            if self.is_cancel_requested():
                self.note_cancelled()
                return
            report = compare_docx_paths(self._left, self._right)
            marked_path: Path | None = None
            unbound = 0
            if self._marked_output is not None and not report.identical:
                if self.is_cancel_requested():
                    self.note_cancelled()
                    return
                self.progress.emit("正在写出标记稿…")
                unbound = export_marked_docx(self._left, self._right, self._marked_output)
                marked_path = self._marked_output
            preview: WordPreview | None = None
            preview_error: str | None = None
            if not report.identical:
                if self.is_cancel_requested():
                    self.note_cancelled()
                    return
                self.progress.emit("正在排版预览…")
                try:
                    preview = build_embedded_preview(self._left, self._right)
                except Exception as exc:  # noqa: BLE001
                    preview_error = str(exc)
            if self.is_cancel_requested():
                self.note_cancelled()
                return
            result = WordCompareJobResult(
                report=report,
                marked_path=marked_path,
                unbound_count=unbound,
                preview=preview,
                preview_error=preview_error,
            )
            self.note_success(result)
            self.finished_ok.emit(result)
        except Exception as exc:  # noqa: BLE001
            self.note_failure(str(exc))
            self.failed.emit(str(exc))


__all__ = ["WordCompareJobResult", "WordCompareWorker"]
