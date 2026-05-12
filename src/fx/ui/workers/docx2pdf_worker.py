"""在后台线程中执行 Word→PDF，优先常驻 COM（Windows），否则 docx2pdf。"""

from __future__ import annotations

from pathlib import Path

from PySide6.QtCore import QObject, QThread, Signal

from fx.services.document_ops import convert_docx_to_pdf_best_available


class Docx2PdfWorker(QThread):
    """
    将单个 ``.docx`` 转为 ``.pdf``。

    转换在子线程执行；成功后由主线程读取输出路径并写入 VFS。宿主应为 ``QWidget`` 等
    :class:`~PySide6.QtCore.QObject`，以便线程随窗口释放。
    """

    STAGE_TOTAL = 3
    """阶段总数，供状态栏进度条 ``total`` 使用。"""

    progress = Signal(int, int, str)
    """阶段当前步、总步数、状态说明（供状态栏任务进度条使用）。"""

    finished_ok = Signal(str)
    """成功时发出生成 PDF 的绝对路径字符串。"""

    failed = Signal(str)

    def __init__(
        self,
        docx_path: Path,
        pdf_path: Path,
        *,
        parent: QObject | None = None,
    ) -> None:
        super().__init__(parent)
        self._docx = docx_path
        self._pdf = pdf_path

    def run(self) -> None:  # type: ignore[override]
        try:
            self.progress.emit(1, self.STAGE_TOTAL, "准备 Word → PDF 转换…")

            def on_msg(msg: str) -> None:
                self.progress.emit(2, self.STAGE_TOTAL, msg)

            convert_docx_to_pdf_best_available(
                self._docx,
                self._pdf,
                progress=on_msg,
            )
            self.progress.emit(self.STAGE_TOTAL, self.STAGE_TOTAL, "转换完成，等待写入…")
            self.finished_ok.emit(str(self._pdf.resolve()))
        except Exception as e:  # noqa: BLE001
            self.failed.emit(str(e))


__all__ = ["Docx2PdfWorker"]
