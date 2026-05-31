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

    进度为**不确定型**（``current=0`` 且 ``total=0``）：Word/docx2pdf 无法提供真实分步进度，
    状态栏仅更新说明文字，避免虚假的「1/3、2/3」阶段误导用户。
    """

    progress = Signal(int, int, str)
    """``current, total, status_text``；``total<=0`` 时表示不确定进度。"""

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

    def _emit_status(self, msg: str) -> None:
        self.progress.emit(0, 0, msg)

    def run(self) -> None:  # type: ignore[override]
        try:
            self._emit_status("正在转换 Word → PDF…")

            def on_msg(msg: str) -> None:
                text = (msg or "").strip()
                self._emit_status(text if text else "正在转换 Word → PDF…")

            convert_docx_to_pdf_best_available(
                self._docx,
                self._pdf,
                progress=on_msg,
            )
            self._emit_status("转换完成，正在写入…")
            self.finished_ok.emit(str(self._pdf.resolve()))
        except Exception as e:  # noqa: BLE001
            self.failed.emit(str(e))


__all__ = ["Docx2PdfWorker"]
