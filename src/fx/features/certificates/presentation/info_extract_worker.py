"""证件信息提取工作线程：避免 OCR 期间阻塞界面。

与 :mod:`fx.features.certificates.presentation.scan_worker` 结构一致：线程内自建 catalog ``Session``，
结束后把结果交回主线程，主线程只负责刷新树与提示。两者互不复用状态，
这样「提取信息」不会影响正在进行的「检查有效期」任务。
"""

from __future__ import annotations

from collections.abc import Callable, Mapping
from pathlib import Path

from loguru import logger
from PySide6.QtCore import QThread, Signal

from fx.features.certificates.application.info_extract import CertInfoExtractOptions, run_cert_info_extract
from fx.core.workspace.catalog import open_workspace_vfs
from fx.presentation.adapters.qt_task_worker import TaskBoundMixin
from fx_certscan.cert_profile import ProfileSet
from fx_certscan.fields import FieldSpec
from fx_certscan.rules import RuleSet

__all__ = ["CertInfoExtractWorker", "default_ocr_engine"]


def default_ocr_engine(image_bytes: bytes) -> list[dict]:
    """使用全局 OCR 设置识别（默认 oar tiny；延迟导入，仅真正开始时加载）。"""
    from layer.ocr.engine import ocr_image

    return ocr_image(image_bytes)


class CertInfoExtractWorker(QThread, TaskBoundMixin):
    """在后台提取指定子树内证件的结构化信息。"""

    progress = Signal(int, int, str)
    """``(已完成, 总数, 当前文件名)``。"""

    finished_with_result = Signal(object)
    """处理结束：:class:`~fx.features.certificates.domain.info_extract_result.CertInfoExtractResult`。"""

    failed = Signal(str)
    """不可恢复错误（工作区打不开等）。"""

    def __init__(
        self,
        workspace_root: Path,
        folder_id: str,
        profile_set: ProfileSet,
        *,
        rule_set: RuleSet | None = None,
        field_registry: Mapping[str, FieldSpec] | None = None,
        ocr: Callable[[bytes], list[dict]] | None = None,
        options: CertInfoExtractOptions | None = None,
        vfs_open: dict[str, object] | None = None,
        parent=None,
    ) -> None:
        super().__init__(parent)
        self._workspace_root = workspace_root
        self._vfs_open = dict(vfs_open or {})
        self._folder_id = folder_id
        self._profile_set = profile_set
        self._rule_set = rule_set
        self._field_registry = field_registry
        self._ocr = ocr or default_ocr_engine
        self._options = options or CertInfoExtractOptions()

    def run(self) -> None:
        try:
            with open_workspace_vfs(self._workspace_root, **self.guarded_vfs_open(self._vfs_open)) as vfs:
                result = run_cert_info_extract(
                    vfs,
                    self._folder_id,
                    ocr=self._ocr,
                    profile_set=self._profile_set,
                    rule_set=self._rule_set,
                    field_registry=self._field_registry,
                    progress=self._emit_progress,
                    should_stop=self.is_cancel_requested,
                    options=self._options,
                )
        except Exception as exc:  # noqa: BLE001
            logger.exception("证件信息提取失败: folder_id={}", self._folder_id)
            message = f"提取失败：{type(exc).__name__}: {exc}"
            self.note_failure(message)
            self.failed.emit(message)
            return
        if getattr(result, "cancelled", False) or self.is_cancel_requested():
            self.note_cancelled()
        else:
            self.note_success(result)
        self.finished_with_result.emit(result)

    def _emit_progress(self, done: int, total: int, name: str) -> None:
        """取消后不再上报，避免界面继续刷新。"""
        if self.is_cancel_requested():
            return
        self.progress.emit(done, total, name)
