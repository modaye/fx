"""在后台线程加载表格数据帧，避免大文件阻塞预览 Tab UI。"""

from __future__ import annotations

import hashlib

import pandas as pd
from PySide6.QtCore import QThread, Signal

from fx.core.document.excel.preview_cache import cached_sheet, remember_sheet
from fx.core.document.excel.reader import EXCEL_PREVIEW_DATA_ROWS
from fx.core.document.excel.service import SpreadsheetService
from fx.presentation.adapters.qt_task_worker import TaskBoundMixin


class SpreadsheetPreviewLoadWorker(QThread, TaskBoundMixin):
    """
    执行 ``SpreadsheetService.load_sheet_from_bytes``（保留 Excel 隐藏列，供预览与批量 Word 生成使用）。

    结果通过 ``finished_ok`` 传给主线程绑定 ``DataFrameTableModel``（pandas 对象跨线程信号传递）。
    """

    preview_ready = Signal(object)
    """大表先交出前若干行，界面可以先滚动。随后 ``finished_ok`` 仍是整表。"""
    finished_ok = Signal(object)
    failed = Signal(str)

    def __init__(
        self,
        raw: bytes,
        *,
        file_name: str,
        sheet_name: str,
        file_format: str,
        parent: QThread | None = None,
    ) -> None:
        super().__init__(parent)
        self._raw = raw
        self._file_name = file_name
        self._sheet_name = sheet_name
        self._file_format = file_format
        self.source_sha256 = ""

    @property
    def sheet_name(self) -> str:
        return self._sheet_name

    def run(self) -> None:  # type: ignore[override]
        ss = SpreadsheetService()
        try:
            df = self._load_sheet(ss)
            if self.is_cancel_requested():
                self.note_cancelled()
                return
            self.source_sha256 = hashlib.sha256(self._raw).hexdigest()
            self.note_success(df)
            self.finished_ok.emit(df)
        except Exception as e:  # noqa: BLE001
            self.note_failure(str(e))
            self.failed.emit(str(e))

    def _is_workbook(self) -> bool:
        fmt = (self._file_format or "").lower()
        if fmt in {".xlsx", ".xlsm", "xlsx", "xlsm", "excel"}:
            return True
        return self._file_name.lower().endswith((".xlsx", ".xlsm"))

    def _load_sheet(self, service: SpreadsheetService) -> pd.DataFrame:
        """Excel 先读一屏。行数没到上限就说明已经是整表，不再读第二遍。"""
        kwargs = {
            "name": self._file_name,
            "sheet_name": self._sheet_name,
            "file_format_hint": self._file_format,
        }
        digest = hashlib.sha256(self._raw).hexdigest()
        cached = cached_sheet(digest, self._sheet_name or "")
        if cached is not None:
            return cached
        if not self._is_workbook():
            frame = service.load_sheet_from_bytes(self._raw, **kwargs)
            remember_sheet(digest, self._sheet_name or "", frame)
            return frame
        preview = service.load_sheet_from_bytes(
            self._raw,
            max_data_rows=EXCEL_PREVIEW_DATA_ROWS,
            **kwargs,
        )
        if self.is_cancel_requested():
            return preview
        if len(preview) < EXCEL_PREVIEW_DATA_ROWS:
            remember_sheet(digest, self._sheet_name or "", preview)
            return preview
        self.preview_ready.emit(preview)
        if self.is_cancel_requested():
            return preview
        frame = service.load_sheet_from_bytes(self._raw, **kwargs)
        remember_sheet(digest, self._sheet_name or "", frame)
        return frame


__all__ = ["SpreadsheetPreviewLoadWorker"]
