"""在后台线程中执行 Word/Excel → PDF。"""

from __future__ import annotations

from pathlib import Path

from PySide6.QtCore import QObject, QThread, Signal

from fx.features.document_ops.application.api import convert_office_to_pdf, is_excel_pdf_source
from fx.presentation.adapters.qt_task_worker import TaskBoundMixin


class Docx2PdfWorker(QThread, TaskBoundMixin):
    """
    将单个 Word（``.docx``/``.docm``）或 Excel（``.xlsx``/``.xls``/``.xlsm``）转为 ``.pdf``。

    转换在子线程执行；成功后由主线程读取输出路径并写入 VFS。宿主应为 ``QWidget`` 等
    :class:`~PySide6.QtCore.QObject`，以便线程随窗口释放。

    进度为**不确定型**（``current=0`` 且 ``total=0``）：Office 自动化无法提供真实分步进度，
    状态栏仅更新说明文字，避免虚假的「1/3、2/3」阶段误导用户。
    """

    progress = Signal(int, int, str)
    """``current, total, status_text``；``total<=0`` 时表示不确定进度。"""

    finished_ok = Signal(str)
    """成功时发出生成 PDF 的绝对路径字符串。"""

    failed = Signal(str)

    def __init__(
        self,
        source_path: Path,
        pdf_path: Path,
        *,
        parent: QObject | None = None,
    ) -> None:
        super().__init__(parent)
        self._source = source_path
        self._pdf = pdf_path

    def _emit_status(self, msg: str) -> None:
        self.progress.emit(0, 0, msg)

    def run(self) -> None:  # type: ignore[override]
        try:
            if self.is_cancel_requested():
                self.note_cancelled()
                return
            label = "Excel → PDF" if is_excel_pdf_source(self._source) else "Word → PDF"
            self._emit_status(f"正在转换 {label}…")

            def on_msg(msg: str) -> None:
                text = (msg or "").strip()
                self._emit_status(text if text else f"正在转换 {label}…")

            convert_office_to_pdf(
                self._source,
                self._pdf,
                progress=on_msg,
            )
            if self.is_cancel_requested():
                self.note_cancelled()
                return
            self._emit_status("转换完成，正在写入…")
            self.note_success(str(self._pdf.resolve()))
            self.finished_ok.emit(str(self._pdf.resolve()))
        except Exception as e:  # noqa: BLE001
            self.note_failure(str(e))
            self.failed.emit(str(e))


__all__ = ["Docx2PdfWorker"]
