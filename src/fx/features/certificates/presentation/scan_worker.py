"""证件有效期扫描工作线程：避免 OCR 期间阻塞界面。

线程内自建 catalog ``Session``（SQLite 已开启 ``check_same_thread=False``），
扫描结束后连同结果一起交回主线程，主线程只负责刷新树与提示。
"""

from __future__ import annotations

from collections.abc import Callable
from pathlib import Path

from loguru import logger
from PySide6.QtCore import QThread, Signal

from fx.features.certificates.application.scan import CertScanOptions, run_cert_scan
from fx.core.workspace.catalog import open_workspace_vfs
from fx.presentation.adapters.qt_task_worker import TaskBoundMixin
from fx_certscan.rules import RuleSet

__all__ = ["CertScanWorker", "default_ocr_engine"]


def default_ocr_engine(image_bytes: bytes) -> list[dict]:
    """
    使用全局 OCR 设置识别（默认 oar tiny）。

    延迟导入 ``layer``：仅真正开始扫描时才加载 OCR 依赖与子进程。
    """
    from layer.ocr.engine import ocr_image

    return ocr_image(image_bytes)


class CertScanWorker(QThread, TaskBoundMixin):
    """
    在后台扫描指定子树内的图片并判断有效期。

    取消：主线程调用 ``requestInterruption()``，线程在每张图片之间协作退出，
    已完成部分仍会生成报告并回传（``result.cancelled`` 为 ``True``）。
    """

    progress = Signal(int, int, str)
    """``(已完成, 总数, 当前文件名)``。"""

    finished_with_result = Signal(object)
    """扫描结束：:class:`~fx.features.certificates.domain.scan_result.CertScanTaskResult`。"""

    failed = Signal(str)
    """不可恢复错误（工作区打不开等）。"""

    def __init__(
        self,
        workspace_root: Path,
        folder_id: str,
        rule_set: RuleSet,
        *,
        ocr: Callable[[bytes], list[dict]] | None = None,
        include_docx_images: bool = True,
        vfs_open: dict[str, object] | None = None,
        parent=None,
    ) -> None:
        super().__init__(parent)
        self._workspace_root = workspace_root
        self._vfs_open = dict(vfs_open or {})
        self._folder_id = folder_id
        self._rule_set = rule_set
        self._ocr = ocr or default_ocr_engine
        self._options = CertScanOptions(scan_docx_images=include_docx_images)

    def run(self) -> None:
        try:
            with open_workspace_vfs(self._workspace_root, **self.guarded_vfs_open(self._vfs_open)) as vfs:
                result = run_cert_scan(
                    vfs,
                    self._folder_id,
                    self._rule_set,
                    ocr=self._ocr,
                    progress=self._emit_progress,
                    should_stop=self.is_cancel_requested,
                    options=self._options,
                )
        except Exception as exc:  # noqa: BLE001
            logger.exception("证件有效期扫描失败: folder_id={}", self._folder_id)
            message = f"扫描失败：{type(exc).__name__}: {exc}"
            self.note_failure(message)
            self.failed.emit(message)
            return
        if getattr(result, "cancelled", False) or self.is_cancel_requested():
            self.note_cancelled()
        else:
            self.note_success(result)
        self.finished_with_result.emit(result)

    def _emit_progress(self, done: int, total: int, name: str) -> None:
        """只在未取消时上报，避免取消后再触发界面刷新。"""
        if self.is_cancel_requested():
            return
        self.progress.emit(done, total, name)
