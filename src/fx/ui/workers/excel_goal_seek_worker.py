"""在后台线程中调用本机 Excel（xlwings）对匹配列执行单变量求解。"""

from __future__ import annotations

import os
import tempfile
from collections.abc import Sequence
from pathlib import Path

from PySide6.QtCore import QThread, Signal

from fx.domain.goal_seek import MatchedGoalSeek
from fx.services.excel_goal_seek_service import run_matched_goal_seek


class ExcelGoalSeekWorker(QThread):
    """
    将工作簿字节写入临时文件，执行 Goal Seek 后读回完整字节。

    与 :class:`~fx.ui.workers.excel_recalc_worker.ExcelRecalcWorker` 相同，COM 仅放在子线程。
    """

    progress = Signal(int, int, str)
    """当前行序号、总行数、状态文案。"""

    finished_ok = Signal(bytes, int, int)
    """``(新工作簿字节, 成功行数, 失败行数)``。"""

    failed = Signal(str)

    def __init__(
        self,
        workbook_bytes: bytes,
        *,
        file_name: str,
        sheet_name: str,
        matched: MatchedGoalSeek,
        excel_rows: Sequence[int],
        parent: QThread | None = None,
    ) -> None:
        super().__init__(parent)
        self._bytes = workbook_bytes
        self._file_name = file_name
        self._sheet_name = sheet_name
        self._matched = matched
        self._excel_rows = list(excel_rows)

    def run(self) -> None:  # type: ignore[override]
        tmp_path: str | None = None
        com_inited = False
        try:
            import sys

            if sys.platform != "win32":
                msg = "Excel 单变量求解需要 Windows 与本机 Microsoft Excel。"
                raise RuntimeError(msg)

            if sys.platform == "win32":
                try:
                    import pythoncom

                    pythoncom.CoInitialize()
                    com_inited = True
                except Exception:  # noqa: BLE001
                    pass

            suffix = Path(self._file_name).suffix or ".xlsx"
            fd, tmp_path = tempfile.mkstemp(prefix="fx_goal_seek_", suffix=suffix)
            os.close(fd)
            p = Path(tmp_path)
            p.write_bytes(self._bytes)

            def _progress(cur: int, total: int, msg: str) -> None:
                self.progress.emit(cur, total, msg)

            ok, fail = run_matched_goal_seek(
                p,
                self._sheet_name,
                self._matched,
                excel_rows=self._excel_rows,
                progress=_progress,
                cancel_check=self.isInterruptionRequested,
            )
            new_bytes = p.read_bytes()
            self.finished_ok.emit(new_bytes, ok, fail)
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


__all__ = ["ExcelGoalSeekWorker"]
