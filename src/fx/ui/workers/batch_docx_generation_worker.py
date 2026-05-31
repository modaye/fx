"""后台线程批量渲染 Word 模板，避免阻塞 UI。"""

from __future__ import annotations

from pathlib import Path

import pandas as pd
from PySide6.QtCore import QThread, Signal
from sqlmodel import Session

from fx.persistence.session import catalog_engine
from fx.services.batch_docx_generation import BatchDocxBatchResult, BatchDocxGenerationService
from fx.services.virtual_fs import VirtualFsService
from fx.storage.port import StoragePort


class BatchDocxGenerationWorker(QThread):
    """在工作空间专用 catalog 会话中执行 :class:`BatchDocxGenerationService`。"""

    progress = Signal(int, int, str)
    """当前序号、总数、状态文案。"""

    finished_ok = Signal(object)
    """成功完成时携带 :class:`~fx.services.batch_docx_generation.BatchDocxBatchResult`。"""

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

    def run(self) -> None:  # type: ignore[override]
        engine = catalog_engine(self._root)
        session = Session(engine)
        try:
            vfs = VirtualFsService(session, StoragePort(self._root))
            svc = BatchDocxGenerationService(self._root)

            def cb(cur: int, total: int, msg: str) -> None:
                self.progress.emit(cur, total, msg)

            result = svc.run(
                vfs,
                data_node_id=self._data_node_id,
                df=self._df,
                row_indices=self._rows,
                template_column=self._tpl_stg_col,
                output_filename_column=self._out_col,
                output_parent_id=self._out_parent,
                conflict_strategy=self._conflict,
                progress=cb,
                interrupt_check=lambda: self.isInterruptionRequested(),
            )
            self.finished_ok.emit(result)
        except Exception as e:  # noqa: BLE001
            if self.isInterruptionRequested():
                self.finished_ok.emit(BatchDocxBatchResult(cancelled=True))
            else:
                self.failed.emit(str(e))
        finally:
            session.close()
            engine.dispose()


__all__ = ["BatchDocxGenerationWorker"]
