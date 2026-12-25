"""在后台线程中调用本机 Excel（xlwings）对匹配列执行单变量求解。"""

from __future__ import annotations

import os
import tempfile
from collections.abc import Sequence
from pathlib import Path

from PySide6.QtCore import QThread, Signal

from fx.domain.goal_seek import MatchedGoalSeek
from fx.core.document.excel.goal_seek import run_matched_goal_seek
from fx.presentation.adapters.qt_task_worker import TaskBoundMixin


class ExcelGoalSeekWorker(QThread, TaskBoundMixin):
    """
    执行 Goal Seek 后读回完整字节。

    若传入 ``workbook_path``（例如外部 Excel 已打开的临时副本），则直接在该路径上求解并
    读回，避免另写一份临时文件导致「预览已更新、外部窗口仍是旧值」。
    否则将 ``workbook_bytes`` 写入临时文件再求解，COM 仅在子线程执行。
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
        workbook_path: Path | None = None,
        parent: QThread | None = None,
    ) -> None:
        super().__init__(parent)
        self._bytes = workbook_bytes
        self._file_name = file_name
        self._sheet_name = sheet_name
        self._matched = matched
        self._excel_rows = list(excel_rows)
        self._workbook_path = Path(workbook_path) if workbook_path is not None else None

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

            if self._workbook_path is not None and self._workbook_path.is_file():
                p = self._workbook_path.resolve()
                # 外部已打开时，以磁盘文件为准；若调用方仍传入内存字节则先写回，保证一致
                if self._bytes:
                    try:
                        p.write_bytes(self._bytes)
                    except OSError:
                        # 文件被 Excel 锁定时跳过预写，直接在已打开簿上求解
                        pass
            else:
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
                cancel_check=self.is_cancel_requested,
            )
            new_bytes = p.read_bytes()
            if self.is_cancel_requested():
                self.note_cancelled()
                return
            self.note_success(new_bytes)
            self.finished_ok.emit(new_bytes, ok, fail)
        except Exception as e:  # noqa: BLE001
            self.note_failure(str(e))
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
