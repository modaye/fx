"""后台线程校验模板 Jinja 标记与数据列是否对齐。"""

from __future__ import annotations

from pathlib import Path

import pandas as pd
from PySide6.QtCore import QThread, Signal

from fx.services.template_marker_validation import (
    TemplateMarkerValidationResult,
    TemplateMarkerValidationService,
)
from fx.services.virtual_fs import VirtualFsService
from fx.services.workspace_catalog import open_workspace_vfs


class TemplateMarkerValidationWorker(QThread):
    """在独立 catalog 会话中执行 :class:`TemplateMarkerValidationService`。"""

    progress = Signal(int, int, str)
    finished_ok = Signal(object)
    """成功完成时携带 :class:`~fx.services.template_marker_validation.TemplateMarkerValidationResult`。"""
    failed = Signal(str)

    def __init__(
        self,
        workspace_root: Path,
        data_node_id: str,
        df: pd.DataFrame,
        row_indices: list[int],
        template_column: str,
        data_source_name: str,
        parent: QThread | None = None,
    ) -> None:
        super().__init__(parent)
        self._root = workspace_root.resolve()
        self._data_node_id = data_node_id
        self._df = df
        self._rows = list(row_indices)
        self._tpl_col = template_column
        self._data_label = data_source_name

    def run(self) -> None:  # type: ignore[override]
        try:
            with open_workspace_vfs(self._root) as vfs:
                self._run_with_vfs(vfs)
        except Exception as e:  # noqa: BLE001
            if self.isInterruptionRequested():
                self.finished_ok.emit(self._cancelled_result())
            else:
                self.failed.emit(str(e))

    def _cancelled_result(self) -> TemplateMarkerValidationResult:
        return TemplateMarkerValidationResult(
            data_source_name=self._data_label,
            total=len(self._rows),
            processed=0,
            ok_count=0,
            bad_count=0,
            cancelled=True,
        )

    def _run_with_vfs(self, vfs: VirtualFsService) -> None:
        svc = TemplateMarkerValidationService(self._root)

        def cb(cur: int, total: int, msg: str) -> None:
            self.progress.emit(cur, total, msg)

        result = svc.run(
            vfs,
            data_node_id=self._data_node_id,
            df=self._df,
            row_indices=self._rows,
            template_column=self._tpl_col,
            data_source_name=self._data_label,
            progress=cb,
            interrupt_check=lambda: self.isInterruptionRequested(),
        )
        self.finished_ok.emit(result)


__all__ = ["TemplateMarkerValidationWorker"]
