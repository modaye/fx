"""本地路径导入工作线程：避免大目录导入时阻塞 UI。"""

from __future__ import annotations

from pathlib import Path

from PySide6.QtCore import QThread, Signal
from sqlmodel import Session

from fx.domain.file_conflict import normalize_file_conflict_strategy
from fx.persistence.session import catalog_engine
from fx.services.virtual_fs import ImportCancelled, VirtualFsService
from fx.storage.port import StoragePort


def count_import_files(sources: list[Path]) -> int:
    """统计待导入项中的文件总数（目录递归计入所有文件）。"""
    n = 0
    for p in sources:
        p = p.resolve()
        if not p.exists():
            continue
        if p.is_file():
            n += 1
        else:
            for c in p.rglob("*"):
                if c.is_file():
                    n += 1
    return n


class LocalImportWorker(QThread):
    """
    在独立线程中创建新的 catalog ``Session`` 并执行导入。

    SQLite 引擎使用 ``check_same_thread=False``，可与主窗口已有连接并发；
    导入进行期间请避免在主线程对同一工作空间做其它写入。

    取消：主线程调用 ``requestInterruption()`` 后，在文件/子目录边界协作退出，
    已写入的部分会保留在 catalog 中。
    """

    progress = Signal(int, int, str)
    """已完成文件数、总计文件数、当前文件名。"""

    job_finished = Signal(str, object)
    """每个顶层任务完成：``target_parent_id``、:class:`~fx.domain.dtos.NodeDTO`。"""

    failed = Signal(str)
    """不可恢复错误（单条消息）。"""

    interrupted = Signal()
    """用户取消（``requestInterruption``）或导入路径内触发 :class:`ImportCancelled`。"""

    all_finished = Signal()
    """全部顶层任务正常结束（未中断）。"""

    def __init__(
        self,
        workspace_root: Path,
        target_parent_id: str,
        jobs: list[tuple[Path, list[str] | None]],
        *,
        conflict_strategy: str = "auto_rename",
        parent: QThread | None = None,
    ) -> None:
        super().__init__(parent)
        self._root = workspace_root.resolve()
        self._target_parent_id = target_parent_id
        self._jobs = jobs
        self._conflict = normalize_file_conflict_strategy(conflict_strategy)

    def run(self) -> None:  # type: ignore[override]
        paths = [p.resolve() for p, _ in self._jobs]
        total = count_import_files(paths)
        if total <= 0:
            total = 1

        engine = catalog_engine(self._root)
        session = Session(engine)
        cancelled = False

        def cancel_check() -> bool:
            return self.isInterruptionRequested()

        try:
            vfs = VirtualFsService(session, StoragePort(self._root))
            done = 0

            def tick(fname: str) -> None:
                nonlocal done
                done += 1
                self.progress.emit(min(done, total), total, fname)

            self.progress.emit(0, total, "开始导入…")

            for src_path, excel_sheets in self._jobs:
                src_path = src_path.resolve()
                if not src_path.exists():
                    continue
                if cancel_check():
                    cancelled = True
                    break
                try:
                    dto = vfs.import_local_path(
                        src_path,
                        self._target_parent_id,
                        excel_visible_sheets=excel_sheets,
                        on_file_imported=tick,
                        conflict=self._conflict,
                        cancel_check=cancel_check,
                    )
                except ImportCancelled:
                    cancelled = True
                    break
                except Exception as e:  # noqa: BLE001
                    self.failed.emit(str(e))
                    return
                self.job_finished.emit(self._target_parent_id, dto)
            if cancelled:
                self.interrupted.emit()
            else:
                self.all_finished.emit()
        finally:
            session.close()
            engine.dispose()


__all__ = ["LocalImportWorker", "count_import_files"]
