"""后台线程校验模板 Jinja 标记与数据列是否对齐。"""

from __future__ import annotations

from pathlib import Path

import pandas as pd
from PySide6.QtCore import QThread, Signal

from fx.domain.template_generation import template_cell_suffix
from fx.services.template_marker_validation import (
    TemplateMarkerValidationResult,
    TemplateMarkerValidationService,
)
from fx.core.vfs.service import VirtualFsService
from fx.core.workspace.catalog import open_workspace_vfs
from fx.ui.task_worker import TaskBoundMixin


class TemplateMarkerValidationWorker(QThread, TaskBoundMixin):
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
        template_columns: list[str],
        data_source_name: str,
        parent: QThread | None = None,
    ) -> None:
        super().__init__(parent)
        self._root = workspace_root.resolve()
        self._data_node_id = data_node_id
        self._df = df
        self._rows = list(row_indices)
        self._tpl_cols = [column for column in template_columns if column]
        self._data_label = data_source_name

    def run(self) -> None:  # type: ignore[override]
        try:
            with open_workspace_vfs(self._root, **self.guarded_vfs_open(None)) as vfs:
                self._run_with_vfs(vfs)
        except Exception as e:  # noqa: BLE001
            if self.is_cancel_requested():
                result = self._cancelled_result()
                self.note_cancelled()
                self.finished_ok.emit(result)
            else:
                self.note_failure(str(e))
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
        if len(self._tpl_cols) <= 1:
            column = self._tpl_cols[0] if self._tpl_cols else ""
            result = svc.run(
                vfs,
                data_node_id=self._data_node_id,
                df=self._df,
                row_indices=self._rows,
                template_column=column,
                data_source_name=self._data_label,
                progress=self._emit_progress,
                interrupt_check=self.is_cancel_requested,
            )
            if result.cancelled or self.is_cancel_requested():
                self.note_cancelled()
            else:
                self.note_success(result)
            self.finished_ok.emit(result)
            return
        many = self._run_many_columns(vfs, svc)
        if many.cancelled or self.is_cancel_requested():
            self.note_cancelled()
        else:
            self.note_success(many)
        self.finished_ok.emit(many)

    def _emit_progress(self, current: int, total: int, message: str) -> None:
        self.progress.emit(current, total, message)

    def _run_many_columns(
        self,
        vfs: VirtualFsService,
        svc: TemplateMarkerValidationService,
    ) -> TemplateMarkerValidationResult:
        """每个勾选行校验所有已对上、且单元格里有模板的列，再合并成一行结果。"""
        grouped: dict[str, list[int]] = {column: [] for column in self._tpl_cols}
        uncovered: list[int] = []
        frame = self._df
        total_rows = len(frame)
        for row_index in self._rows:
            if row_index < 0 or row_index >= total_rows:
                uncovered.append(row_index)
                continue
            hits = [
                column
                for column in self._tpl_cols
                if column in frame.columns and template_cell_suffix(frame.iloc[row_index][column])
            ]
            if not hits:
                uncovered.append(row_index)
                continue
            for column in hits:
                grouped[column].append(row_index)

        details_by_row: dict[int, list[tuple[str, str]]] = {}
        errors_by_row: dict[int, list[str]] = {}
        cancelled = False
        for column in self._tpl_cols:
            rows = grouped[column]
            if not rows or cancelled:
                continue
            part = svc.run(
                vfs,
                data_node_id=self._data_node_id,
                df=frame,
                row_indices=rows,
                template_column=column,
                data_source_name=self._data_label,
                interrupt_check=self.is_cancel_requested,
            )
            if part.cancelled:
                cancelled = True
            for row_index, status, detail in part.row_details:
                details_by_row.setdefault(row_index, []).append((status, f"列「{column}」{detail}"))
            for row_index, err in part.errors:
                errors_by_row.setdefault(row_index, []).append(f"列「{column}」{err}")
            self.progress.emit(len(details_by_row), len(self._rows), f"已校验列「{column}」")

        result = TemplateMarkerValidationResult(
            data_source_name=self._data_label,
            total=len(self._rows),
            processed=0,
            ok_count=0,
            bad_count=0,
            cancelled=cancelled,
        )
        for row_index in self._rows:
            if row_index in uncovered:
                message = "已对上的模板列里都没有可识别的模板文件"
                result.bad_count += 1
                result.errors.append((row_index, message))
                result.row_details.append((row_index, "模板缺失", message))
            else:
                parts = details_by_row.get(row_index, [])
                if not parts:
                    continue
                failed = [status for status, _text in parts if status != "通过"]
                detail = "\n".join(text for _status, text in parts)
                if failed or row_index in errors_by_row:
                    result.bad_count += 1
                    err = "\n".join(errors_by_row.get(row_index, [])) or detail
                    result.errors.append((row_index, err))
                    result.row_details.append((row_index, failed[0] if failed else "失败", detail))
                else:
                    result.ok_count += 1
                    result.row_details.append((row_index, "通过", detail))
            result.processed += 1
        return result


__all__ = ["TemplateMarkerValidationWorker"]
