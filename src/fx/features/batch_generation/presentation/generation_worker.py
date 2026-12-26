"""后台线程批量渲染模板（Word / Excel），避免阻塞 UI。"""

from __future__ import annotations

import hashlib
from collections.abc import Callable
from pathlib import Path

import pandas as pd
from PySide6.QtCore import QThread, Signal

from fx.features.batch_generation.application.api import (
    BatchDocxBatchResult,
    BatchDocxGenerationService,
    rows_for_template_format,
)
from fx.core.document.excel.service import SpreadsheetService
from fx.core.document.templates.base import TemplateFormat
from fx.core.vfs.service import VirtualFsService
from fx.core.workspace.catalog import open_workspace_vfs
from fx.presentation.adapters.qt_task_worker import TaskBoundMixin


class GenerationSourceError(ValueError):
    """工作区数据表无法用于本次生成。"""


class GenerationRowsEmptyError(ValueError):
    """勾选（或刷新后的）数据行中没有使用该格式模板的行。"""


def resolve_generation_dataframe(
    snapshot: pd.DataFrame,
    *,
    source_sha256: str,
    workspace_bytes: bytes | None,
    row_indices: list[int],
    load_fresh: Callable[[bytes], pd.DataFrame],
) -> pd.DataFrame:
    """
    选择本次生成使用的数据表。

    工作区字节与预览加载时的摘要一致时，直接用已经在内存中的表。
    读不到工作区字节，或摘要已变但解析失败时，抛出
    :class:`GenerationSourceError`，不再用点击生成时的快照继续生成。
    新表盖不住已勾选的行时同样抛出。
    """
    if workspace_bytes is None:
        raise GenerationSourceError(
            "无法读取工作区中的数据表，已停止生成。请重新加载表格后再生成。"
        )
    if source_sha256 and hashlib.sha256(workspace_bytes).hexdigest() == source_sha256:
        return snapshot
    try:
        fresh = load_fresh(workspace_bytes)
    except Exception as exc:  # noqa: BLE001
        raise GenerationSourceError(
            "数据文件已更新，但无法解析新表，已停止生成。请重新加载表格后再生成。"
        ) from exc
    if row_indices and max(row_indices) >= len(fresh):
        overflow = [index + 1 for index in row_indices if index >= len(fresh)]
        listed = "、".join(str(number) for number in overflow[:8])
        if len(overflow) > 8:
            listed += "…"
        raise GenerationSourceError(
            f"数据文件已更新，新表共 {len(fresh)} 行，无法生成已勾选的第 {listed} 行。"
            "请重新加载表格后再生成。"
        )
    return fresh


class BatchDocxGenerationWorker(QThread, TaskBoundMixin):
    """在工作空间专用 catalog 会话中执行 :class:`BatchDocxGenerationService`。

    ``template_format`` 指定本次只生成哪一种格式：Word 与 Excel 按钮各自成批，
    勾选行中模板后缀不匹配的行会被跳过（数据文件在此期间被改过时也不会混生成）。
    """

    progress = Signal(int, int, str)
    """当前序号、总数、状态文案。"""

    finished_ok = Signal(object)
    """成功完成时携带 :class:`~fx.features.batch_generation.infrastructure.batch_docx.service.BatchDocxBatchResult`。"""

    failed = Signal(str)

    def __init__(
        self,
        workspace_root: Path,
        data_node_id: str,
        df: pd.DataFrame,
        row_indices: list[int],
        template_column: str,
        output_filename_column: str | None,
        output_parent_id: str,
        conflict_strategy: str,
        *,
        template_format: TemplateFormat,
        file_name: str = "",
        sheet_name: str = "",
        file_format: str = "",
        source_sha256: str = "",
        vfs_open: dict[str, object] | None = None,
        parent: QThread | None = None,
    ) -> None:
        super().__init__(parent)
        self._root = workspace_root.resolve()
        self._data_node_id = data_node_id
        self._df = df
        self._rows = list(row_indices)
        self._tpl_stg_col = template_column
        self._out_col = output_filename_column
        self._out_parent = output_parent_id
        self._conflict = conflict_strategy
        self._template_format = template_format
        self._file_name = file_name
        self._sheet_name = sheet_name
        self._file_format = file_format
        self._source_sha256 = source_sha256
        self._vfs_open = dict(vfs_open or {})

    @property
    def template_format(self) -> TemplateFormat:
        """本次任务生成的文档格式。"""
        return self._template_format

    def _load_latest_dataframe(self, vfs: VirtualFsService) -> pd.DataFrame:
        """
        生成前核对工作区里的数据文件。

        字节与当前预览一致时不再解析表格。保存同步已经写入新内容时，重新解析后再生成。
        读取或解析失败时抛出 :class:`GenerationSourceError`，不再使用点击生成时的快照。
        """
        if not self._file_name:
            return self._df
        try:
            raw = vfs.read_file_bytes(self._data_node_id)
        except Exception as exc:  # noqa: BLE001
            raise GenerationSourceError(
                "无法读取工作区中的数据表，已停止生成。请重新加载表格后再生成。"
            ) from exc
        return resolve_generation_dataframe(
            self._df,
            source_sha256=self._source_sha256,
            workspace_bytes=raw,
            row_indices=self._rows,
            load_fresh=lambda data: SpreadsheetService().load_sheet_from_bytes(
                data,
                name=self._file_name,
                sheet_name=self._sheet_name or None,
                file_format_hint=self._file_format or None,
            ),
        )

    def _select_rows(self, df: pd.DataFrame) -> list[int]:
        """只保留模板后缀等于本次格式的行；一行都没有时给出明确错误。"""
        rows = rows_for_template_format(
            df,
            self._rows,
            self._tpl_stg_col,
            self._template_format,
        )
        if not rows:
            display = self._template_format.display_name
            raise GenerationRowsEmptyError(
                f"没有可用于生成 {display} 文档的数据行："
                f"「模板文件」列需以 {self._template_format.suffix} 结尾。",
            )
        return rows

    def run(self) -> None:  # type: ignore[override]
        try:
            with open_workspace_vfs(self._root, **self.guarded_vfs_open(self._vfs_open)) as vfs:
                self._run_with_vfs(vfs)
        except Exception as e:  # noqa: BLE001
            if self.is_cancel_requested():
                self.note_cancelled()
                self.finished_ok.emit(BatchDocxBatchResult(cancelled=True))
            else:
                self.note_failure(str(e))
                self.failed.emit(str(e))

    def _run_with_vfs(self, vfs: VirtualFsService) -> None:
        df = self._load_latest_dataframe(vfs)
        rows = self._select_rows(df)
        svc = BatchDocxGenerationService(self._root)

        def cb(cur: int, total: int, msg: str) -> None:
            self.progress.emit(cur, total, msg)

        result = svc.run(
            vfs,
            data_node_id=self._data_node_id,
            df=df,
            row_indices=rows,
            template_column=self._tpl_stg_col,
            output_filename_column=self._out_col,
            output_parent_id=self._out_parent,
            conflict_strategy=self._conflict,
            progress=cb,
            interrupt_check=self.is_cancel_requested,
        )
        if result.cancelled or self.is_cancel_requested():
            self.note_cancelled()
        else:
            self.note_success(result)
        self.finished_ok.emit(result)


__all__ = [
    "BatchDocxGenerationWorker",
    "GenerationRowsEmptyError",
    "GenerationSourceError",
    "resolve_generation_dataframe",
]
