"""本机文件夹的证件扫描与信息提取线程。

与工作区线程分开：这里不打开工作区数据库，只读用户选中的磁盘目录，
把 Excel 写到同级的「证件扫描结果」。
"""

from __future__ import annotations

from collections.abc import Callable, Mapping
from datetime import datetime
from pathlib import Path

from loguru import logger
from PySide6.QtCore import QThread, Signal

from fx.features.certificates.application.api import extract_local_folder, scan_local_folder
from fx.presentation.adapters.qt_task_worker import TaskBoundMixin
from fx_certscan.cert_profile import ProfileSet
from fx_certscan.fields import FieldSpec
from fx_certscan.rules import RuleSet

__all__ = ["CertLocalInfoWorker", "CertLocalScanWorker"]


def _default_ocr(image_bytes: bytes) -> list[dict]:
    """延迟加载 OCR，只有真正开始扫描时才拉起引擎。"""
    from layer.ocr.engine import ocr_image

    return ocr_image(image_bytes)


class CertLocalScanWorker(QThread, TaskBoundMixin):
    """后台检查本机文件夹里的证件有效期。"""

    progress = Signal(int, int, str)
    finished_with_result = Signal(object)
    failed = Signal(str)

    def __init__(
        self,
        folder: Path,
        rule_set: RuleSet,
        *,
        include_docx: bool = True,
        ocr: Callable[[bytes], list[dict]] | None = None,
        parent=None,
    ) -> None:
        super().__init__(parent)
        self._folder = folder
        self._rule_set = rule_set
        self._include_docx = include_docx
        self._ocr = ocr or _default_ocr

    def run(self) -> None:
        try:
            result = scan_local_folder(
                self._folder,
                self._rule_set,
                ocr=self._ocr,
                include_docx=self._include_docx,
                progress=self._emit_progress,
                should_stop=self.is_cancel_requested,
            )
        except Exception as exc:  # noqa: BLE001
            logger.exception("本机证件有效期扫描失败: {}", self._folder)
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
        if self.is_cancel_requested():
            return
        self.progress.emit(done, total, name)


class CertLocalInfoWorker(QThread, TaskBoundMixin):
    """后台提取本机文件夹里的证件信息。"""

    progress = Signal(int, int, str)
    finished_with_result = Signal(object)
    failed = Signal(str)

    def __init__(
        self,
        folder: Path,
        profile_set: ProfileSet,
        *,
        rule_set: RuleSet | None = None,
        field_registry: Mapping[str, FieldSpec] | None = None,
        ocr: Callable[[bytes], list[dict]] | None = None,
        parent=None,
    ) -> None:
        super().__init__(parent)
        self._folder = folder
        self._profile_set = profile_set
        self._rule_set = rule_set
        self._field_registry = field_registry
        self._ocr = ocr or _default_ocr

    def run(self) -> None:
        try:
            result = extract_local_folder(
                self._folder,
                ocr=self._ocr,
                profiles=self._profile_set,
                rule_set=self._rule_set,
                field_registry=self._field_registry,
                progress=self._emit_progress,
                should_stop=self.is_cancel_requested,
                stamp=datetime.now().strftime("%Y%m%d_%H%M%S"),
            )
        except Exception as exc:  # noqa: BLE001
            logger.exception("本机证件信息提取失败: {}", self._folder)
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
        if self.is_cancel_requested():
            return
        self.progress.emit(done, total, name)
