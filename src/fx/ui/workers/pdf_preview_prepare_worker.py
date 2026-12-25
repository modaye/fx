"""在后台线程将字节写入临时文件，减轻主线程在超大 PDF 落盘时的卡顿。"""

from __future__ import annotations

import os
import tempfile
from pathlib import Path

from PySide6.QtCore import QThread, Signal

from fx.presentation.adapters.qt_task_worker import TaskBoundMixin


class PdfPreviewPrepareWorker(QThread, TaskBoundMixin):
    """
    将内存中的 PDF 字节写入临时路径。

    注：``QPdfDocument.load`` 仍在主线程执行（Qt 对象线程亲和性要求）。
    """

    finished_ok = Signal(str)
    failed = Signal(str)

    def __init__(
        self,
        data: bytes,
        *,
        filename_hint: str,
        prefix: str = "fx_pdf_",
        parent: QThread | None = None,
    ) -> None:
        super().__init__(parent)
        self._data = data
        self._filename_hint = filename_hint
        self._prefix = prefix

    def run(self) -> None:  # type: ignore[override]
        try:
            if self.is_cancel_requested():
                self.note_cancelled()
                return
            suffix = Path(self._filename_hint).suffix.lower() or ".pdf"
            fd, tmp = tempfile.mkstemp(prefix=self._prefix, suffix=suffix)
            try:
                os.write(fd, self._data)
            finally:
                os.close(fd)
            path = str(Path(tmp).resolve())
            if self.is_cancel_requested():
                self.note_cancelled()
                return
            self.note_success(path)
            self.finished_ok.emit(path)
        except Exception as e:  # noqa: BLE001
            self.note_failure(str(e))
            self.failed.emit(str(e))


__all__ = ["PdfPreviewPrepareWorker"]
