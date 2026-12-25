"""在后台线程中执行 layer 子项目的 Office → 双层 PDF，避免阻塞 UI。"""

from __future__ import annotations

import logging
import traceback
from pathlib import Path

from PySide6.QtCore import QObject, QThread, Signal

from fx.presentation.adapters.qt_task_worker import TaskBoundMixin

_LOG = logging.getLogger(__name__)


def _user_message_for_layer_failure(exc: BaseException) -> str:
    """将底层异常整理为对话框可读说明；完整堆栈写入 logging。"""
    msg = str(exc).strip() or repr(exc)
    _LOG.error("Layer 双层 PDF 失败: %s", msg, exc_info=True)
    detail = traceback.format_exc()
    _LOG.debug("Layer 双层 PDF 堆栈:\n%s", detail)

    low = msg.lower()
    if isinstance(exc, FileNotFoundError) or any(
        x in msg for x in ("WinError 2", "werror 2", "系统找不到指定的文件", "[WinError 2]")
    ):
        msg += (
            "\n\n【排查】\n"
            "• oar-ocr-json：设置环境变量 LAYER_OAROCR_EXE 指向 oar-ocr-json.exe，"
            "或在 layer/oar-ocr-json 下执行 cargo build --release"
            "（产物在 build/oar-ocr-json/release，分发用 nox -s share）。\n"
            "• Office：需本机可调用 Word/Excel；确认源文件可被打开。\n"
            "完整错误见日志（logging / 控制台）。"
        )
    return msg


class LayerDoublePdfWorker(QThread, TaskBoundMixin):
    """
    将单个 Word/Excel 转为双层 PDF（页面栅格化为图像层，并根据 OCR 写入可选中透明文本层）。

    实际转换由 ``layer`` 工作区包完成（Office COM + PyMuPDF + oar-ocr-json）；本线程只做调度，
    以便主界面响应。宿主应为 :class:`~PySide6.QtCore.QObject` 子类（如主窗口），便于随窗口释放。

    ``layer`` 在 :meth:`run` 内惰性导入，避免在仅加载 fx 模块时即初始化 OCR 子进程。

    进度为**不确定型**（``current=0`` 且 ``total=0``）：转换过程无法提供真实分步进度，
    状态栏仅更新说明文字，避免虚假的「1/3、2/3」阶段误导用户。
    """

    DEFAULT_DPI = 300
    """与 ``layer.run_task`` 默认栅格化 DPI 对齐。"""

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
        dpi: int = DEFAULT_DPI,
        parent: QObject | None = None,
    ) -> None:
        super().__init__(parent)
        self._docx = docx_path
        self._pdf = pdf_path
        self._dpi = dpi

    def _emit_status(self, msg: str) -> None:
        self.progress.emit(0, 0, msg)

    def run(self) -> None:  # type: ignore[override]
        docx = self._docx.resolve()
        pdf = self._pdf.resolve()
        try:
            if self.is_cancel_requested():
                self.note_cancelled()
                return
            _LOG.info(
                "Layer 双层 PDF 开始 docx=%s pdf_out=%s dpi=%s",
                docx,
                pdf,
                self._dpi,
            )
            self._emit_status("正在转换 Office → 双层 PDF（可能较久）…")
            # 惰性导入：避免 import fx 时拉起 oar-ocr-json 子进程
            from layer import main as layer_office_to_double_pdf

            out = layer_office_to_double_pdf(
                str(docx),
                dpi=self._dpi,
                output_path=str(pdf),
            )
            resolved = Path(out).resolve()
            if self.is_cancel_requested():
                self.note_cancelled()
                return
            _LOG.info("Layer 双层 PDF 完成: %s", resolved)
            self._emit_status("转换完成，等待写入…")
            self.note_success(str(resolved))
            self.finished_ok.emit(str(resolved))
        except Exception as e:  # noqa: BLE001
            message = _user_message_for_layer_failure(e)
            self.note_failure(message)
            self.failed.emit(message)


__all__ = ["LayerDoublePdfWorker"]
