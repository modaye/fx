"""在后台线程加载表格数据帧，避免大文件阻塞预览 Tab UI。"""

from __future__ import annotations

from PySide6.QtCore import QThread, Signal

from fx.services.spreadsheet_service import SpreadsheetService, drop_hidden_excel_columns_bytes


class SpreadsheetPreviewLoadWorker(QThread):
    """
    执行 ``SpreadsheetService.load_sheet_from_bytes`` 及 Excel 隐藏列剔除。

    结果通过 ``finished_ok`` 传给主线程绑定 ``DataFrameTableModel``（pandas 对象跨线程信号传递）。
    """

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

    def run(self) -> None:  # type: ignore[override]
        ss = SpreadsheetService()
        try:
            df = ss.load_sheet_from_bytes(
                self._raw,
                name=self._file_name,
                sheet_name=self._sheet_name,
                file_format_hint=self._file_format,
            )
            if self._file_format in {".xlsx", ".xlsm"}:
                df = drop_hidden_excel_columns_bytes(df, self._raw, self._sheet_name)
            self.finished_ok.emit(df)
        except Exception as e:  # noqa: BLE001
            self.failed.emit(str(e))


__all__ = ["SpreadsheetPreviewLoadWorker"]
