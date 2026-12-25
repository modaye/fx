"""Word 预览的 docx2pdf 编排：单线程排队、过期结果作废、临时 PDF 输出路径。

同一时刻只跑一个转换；转换进行中再来的请求记为待重转，旧结果按序号丢弃；外部保存
代次由宿主校验。本模块只负责线程与序号，界面切换与临时文件留存在宿主里。
"""

from __future__ import annotations

import os
import tempfile
from pathlib import Path
from typing import Protocol

from PySide6.QtCore import QTimer
from PySide6.QtWidgets import QWidget

from fx.features.document_ops.presentation.docx2pdf_worker import Docx2PdfWorker
from fx.presentation.adapters.qt_task_runtime import attach_task_worker
from fx.presentation.adapters.qt_task_worker import request_worker_cancel

__all__ = ["DocxPdfConversion", "DocxPdfSink"]

_QUEUED_STATUS_MS = 3500


class DocxPdfSink(Protocol):
    """转换编排需要宿主提供的界面入口与代次校验。"""

    def conversion_parent(self) -> QWidget:
        """线程与临时文件的父对象。"""

    def show_converting(self) -> None:
        """切到「正在准备预览」等待页。"""

    def emit_status(self, message: str, timeout_ms: int) -> None:
        """状态栏短消息。"""

    def active_external_generation(self) -> int | None:
        """发起本次转换时生效的外部保存代次。"""

    def accepts_external_generation(self, generation: int | None) -> bool:
        """该代次仍是最新时才允许显示结果。"""

    def on_progress(self, message: str) -> None:
        """仍在有效序号内的一次进度说明。"""

    def on_pdf_ready(self, pdf_path: Path, external_generation: int | None) -> None:
        """成功产出 PDF，交由宿主装载与展示。"""

    def on_pdf_failed(self, error: str) -> None:
        """转换失败，交由宿主决定是否回退。"""

    def rerun_conversion(self) -> None:
        """排队期间被作废的那次结果收尾后，用最新文档重转。"""


class DocxPdfConversion:
    """持有转换序号、在途线程与待重转请求。"""

    def __init__(self, sink: DocxPdfSink) -> None:
        self._sink = sink
        self._seq = 0
        self._worker: Docx2PdfWorker | None = None
        self._pending_path: Path | None = None

    @property
    def sequence(self) -> int:
        """当前序号；每次发起或作废都会递增。"""
        return self._seq

    def invalidate(self) -> None:
        """作废在途结果（宿主换了字节或即将销毁）。"""
        self._seq += 1

    def start(self, docx_path: Path) -> None:
        """发起一次转换；已有转换在跑时只记录待重转。"""
        if self._worker is not None and self._worker.isRunning():
            # 一次只跑一个 Word 转换。先作废正在进行的结果，结束后再用最新文档重转。
            self._pending_path = docx_path
            self._seq += 1
            self._sink.emit_status("上次 Word 转 PDF 尚未结束，已排队等待…", _QUEUED_STATUS_MS)
            return

        self._sink.show_converting()
        self._seq += 1
        seq = self._seq
        generation = self._sink.active_external_generation()

        fd, tmp = tempfile.mkstemp(prefix="fx_docx_pdf_", suffix=".pdf")
        os.close(fd)
        out_pdf = Path(tmp)

        worker = Docx2PdfWorker(docx_path, out_pdf, parent=self._sink.conversion_parent())
        self._worker = worker
        worker.progress.connect(lambda _cur, _tot, msg, s=seq: self._on_progress(s, msg))
        worker.finished_ok.connect(lambda p, s=seq, ext=generation: self._on_ready(s, p, ext))
        worker.failed.connect(lambda err, s=seq: self._on_failed(s, err))
        worker.finished.connect(lambda w=worker: self._on_worker_finished(w))
        attach_task_worker(
            self._sink.conversion_parent(),
            worker,
            name="Word 预览转 PDF",
            workspace_bound=True,
        )
        worker.start()

    def shutdown(self) -> None:
        """作废结果并等线程退出，供 Tab 销毁前调用。"""
        self.invalidate()
        self._pending_path = None
        worker = self._worker
        self._worker = None
        if worker is None:
            return
        worker.blockSignals(True)
        if worker.isRunning():
            request_worker_cancel(worker)
            if not worker.wait(300_000):
                worker.setParent(None)
                worker.finished.connect(worker.deleteLater)
                return
        worker.setParent(None)
        worker.deleteLater()

    def _on_progress(self, seq: int, message: str) -> None:
        if seq != self._seq:
            return
        self._sink.on_progress(message)

    def _on_ready(self, seq: int, pdf_path_str: str, generation: int | None) -> None:
        if seq != self._seq or not self._sink.accepts_external_generation(generation):
            _discard(pdf_path_str)
            return
        self._sink.on_pdf_ready(Path(pdf_path_str), generation)

    def _on_failed(self, seq: int, error: str) -> None:
        if seq != self._seq:
            return
        self._sink.on_pdf_failed(error)

    def _on_worker_finished(self, worker: Docx2PdfWorker) -> None:
        if worker is not self._worker:
            # 旧转换结束时，不能清掉已经为外部保存启动的下一次转换。
            return
        self._worker = None
        pending = self._pending_path
        self._pending_path = None
        if pending is not None:
            # 用当前预览文件重转，不沿用排队时的旧路径。
            QTimer.singleShot(0, self._sink.rerun_conversion)


def _discard(pdf_path_str: str) -> None:
    try:
        Path(pdf_path_str).unlink(missing_ok=True)
    except OSError:
        pass
