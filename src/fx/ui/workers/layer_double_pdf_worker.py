"""在后台线程中执行 layer 子项目的 Word → 双层 PDF，避免阻塞 UI。"""

from __future__ import annotations

import logging
import traceback
from pathlib import Path

from PySide6.QtCore import QObject, QThread, Signal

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
            "• PaddleOCR-json：设置环境变量 LAYER_PADDLEOCR_EXE 指向 PaddleOCR-json.exe，"
            "或将 PaddleOCR-json_v1.4.1_windows_x64 放在 layer 项目根目录（与 pyproject 同级）"
            "或 layer 包目录下。\n"
            "• Word：需本机可调用 Word.Application；确认临时 .docx 可被打开。\n"
            "完整错误见日志（logging / 控制台）。"
        )
    return msg


class LayerDoublePdfWorker(QThread):
    """
    将单个 ``.docx`` 转为双层 PDF（页面栅格化为图像层，并根据 OCR 写入可选中透明文本层）。

    实际转换由 ``layer`` 工作区包完成（Word COM + PyMuPDF + PaddleOCR-json）；本线程只做调度，
    以便主界面响应。宿主应为 :class:`~PySide6.QtCore.QObject` 子类（如主窗口），便于随窗口释放。

    ``layer`` 在 :meth:`run` 内惰性导入，避免在仅加载 fx 模块时即初始化 OCR 子进程。
    """

    STAGE_TOTAL = 3
    """阶段总数，供状态栏进度条 ``total`` 使用。"""

    DEFAULT_DPI = 300
    """与 ``layer.run_task`` 默认栅格化 DPI 对齐。"""

    progress = Signal(int, int, str)
    """阶段当前步、总步数、状态说明。"""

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

    def run(self) -> None:  # type: ignore[override]
        docx = self._docx.resolve()
        pdf = self._pdf.resolve()
        try:
            _LOG.info(
                "Layer 双层 PDF 开始 docx=%s pdf_out=%s dpi=%s",
                docx,
                pdf,
                self._dpi,
            )
            self.progress.emit(
                1,
                self.STAGE_TOTAL,
                "正在调用 layer：Word 导出与 OCR 双层合成（可能较久）…",
            )
            # 惰性导入：避免 import fx 时拉起 PaddleOCR-json 子进程
            from layer import main as layer_word_to_double_pdf

            self.progress.emit(2, self.STAGE_TOTAL, "layer 处理中…")
            out = layer_word_to_double_pdf(
                str(docx),
                dpi=self._dpi,
                output_path=str(pdf),
            )
            resolved = Path(out).resolve()
            _LOG.info("Layer 双层 PDF 完成: %s", resolved)
            self.progress.emit(self.STAGE_TOTAL, self.STAGE_TOTAL, "转换完成，等待写入…")
            self.finished_ok.emit(str(resolved))
        except Exception as e:  # noqa: BLE001
            self.failed.emit(_user_message_for_layer_failure(e))


__all__ = ["LayerDoublePdfWorker"]
