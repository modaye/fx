"""在后台线程中调用本机 Excel（xlwings）重算工作簿，避免阻塞 UI。"""

from __future__ import annotations

import os
import tempfile
from pathlib import Path

from PySide6.QtCore import QThread, Signal

from fx.services.excel_workbook_editor import recalculate_excel_workbook_with_xlwings


class ExcelRecalcWorker(QThread):
    """
    对已合并的工作簿字节落临时文件、用 Excel 全量重算并读回字节。

    调用方应在主线程先完成 ``apply_sheet_edits_to_workbook_bytes`` 等纯 Python 合并，
    再将结果字节交给本线程，仅把 COM/Excel 自动化放在子线程执行。
    """

    finished_ok = Signal(bytes)
    """重算成功，携带新工作簿完整字节。"""
    failed = Signal(str)
    """重算或读回临时文件失败时的错误信息。"""

    def __init__(
        self,
        merged_workbook: bytes,
        *,
        temp_suffix: str,
        parent: QThread | None = None,
    ) -> None:
        super().__init__(parent)
        self._merged = merged_workbook
        self._suffix = temp_suffix if temp_suffix.startswith(".") else f".{temp_suffix}"

    def run(self) -> None:  # type: ignore[override]
        tmp_path: str | None = None
        com_inited = False
        try:
            import sys

            if sys.platform == "win32":
                try:
                    import pythoncom

                    pythoncom.CoInitialize()
                    com_inited = True
                except Exception:  # noqa: BLE001
                    pass
            fd, tmp_path = tempfile.mkstemp(prefix="fx_xl_recalc_", suffix=self._suffix)
            os.close(fd)
            p = Path(tmp_path)
            p.write_bytes(self._merged)
            recalculate_excel_workbook_with_xlwings(p)
            new_bytes = p.read_bytes()
            self.finished_ok.emit(new_bytes)
        except Exception as e:  # noqa: BLE001
            self.failed.emit(str(e))
        finally:
            if tmp_path:
                try:
                    Path(tmp_path).unlink(missing_ok=True)
                except OSError:
                    pass
            if com_inited:
                try:
                    import pythoncom

                    pythoncom.CoUninitialize()
                except Exception:  # noqa: BLE001
                    pass


__all__ = ["ExcelRecalcWorker"]
