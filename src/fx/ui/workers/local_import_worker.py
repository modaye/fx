"""本地路径导入工作线程：避免大目录导入时阻塞 UI。"""

from __future__ import annotations

from pathlib import Path
from threading import Event

from PySide6.QtCore import QThread, Signal

from fx.domain.file_conflict import normalize_file_conflict_strategy
from fx.core.document.excel.metadata import excel_import_file_extra, list_sheet_names_from_path
from fx.domain.local_import import should_skip_local_import_filename
from fx.core.vfs.local_import import is_link_like, iter_import_files
from fx.core.vfs.service import ImportCancelled
from fx.core.workspace.catalog import open_workspace_vfs
from fx.presentation.adapters.qt_task_worker import TaskBoundMixin


def _all_sheet_names(path: Path, picked: list[str] | None) -> list[str] | None:
    """
    导入当时工作簿里的全部工作表名。

    记下这份基准，以后才能分清"用户主动排除的表"和"工作簿后来新增的表"。
    只有确实做过工作表选择的导入才需要，读不出来时返回 ``None``。
    """
    if picked is None:
        return None
    try:
        return list_sheet_names_from_path(path)
    except Exception:  # noqa: BLE001
        return None


def count_import_files(sources: list[Path]) -> int:
    """统计待导入项中的文件总数（目录递归计入所有文件，不跟随联接和符号链接）。"""
    n = 0
    for p in sources:
        if is_link_like(p):
            continue
        p = p.resolve()
        if not p.exists():
            continue
        if p.is_file():
            if not should_skip_local_import_filename(p.name):
                n += 1
        else:
            n += sum(1 for _ in iter_import_files(p))
    return n


class LocalImportWorker(QThread, TaskBoundMixin):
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

    file_access_error = Signal(str, str)
    """读取本机文件失败：``path``、错误说明。主线程须调用 :meth:`resolve_file_access_error`。"""

    all_finished = Signal()
    """全部顶层任务正常结束（未中断）。"""

    def __init__(
        self,
        workspace_root: Path,
        target_parent_id: str,
        jobs: list[tuple[Path, list[str] | None]],
        *,
        conflict_strategy: str = "auto_rename",
        vfs_open: dict[str, object] | None = None,
        parent: QThread | None = None,
    ) -> None:
        super().__init__(parent)
        self._root = workspace_root.resolve()
        self._vfs_open = dict(vfs_open or {})
        self._target_parent_id = target_parent_id
        self._jobs = jobs
        self._conflict = normalize_file_conflict_strategy(conflict_strategy)
        self._decision_event = Event()
        self._decision: str | None = None
        self._apply_all_decision: str | None = None
        self._auto_retry_attempted: set[str] = set()

    def resolve_file_access_error(self, decision: str, *, apply_all: bool = False) -> None:
        """
        主线程回复文件读取失败的处理策略。

        ``decision`` 为 ``retry`` / ``skip`` / ``cancel``；``apply_all`` 为 True 时，
        ``skip`` 和 ``cancel`` 会直接应用到后续同类错误，``retry`` 每个文件只自动重试一次，
        避免同一被占用文件无限快速循环。
        """
        d = decision if decision in {"retry", "skip", "cancel"} else "cancel"
        if apply_all:
            self._apply_all_decision = d
        self._decision = d
        self._decision_event.set()

    def run(self) -> None:  # type: ignore[override]
        paths = [p.resolve() for p, _ in self._jobs]
        total = count_import_files(paths)
        if total <= 0:
            total = 1

        cancelled = False

        def cancel_check() -> bool:
            return self.is_cancel_requested()

        with open_workspace_vfs(self._root, **self.guarded_vfs_open(self._vfs_open)) as vfs:
            done = 0

            def tick(fname: str) -> None:
                nonlocal done
                done += 1
                self.progress.emit(min(done, total), total, fname)

            def handle_read_error(path: Path, error: Exception) -> str:
                key = str(path.resolve())
                if self._apply_all_decision is not None:
                    if self._apply_all_decision != "retry":
                        return self._apply_all_decision
                    if key not in self._auto_retry_attempted:
                        self._auto_retry_attempted.add(key)
                        return "retry"

                self._decision = None
                self._decision_event.clear()
                self.file_access_error.emit(key, str(error))
                while not self._decision_event.wait(0.1):
                    if cancel_check():
                        return "cancel"
                return self._decision or "cancel"

            self.progress.emit(0, total, "开始导入…")

            for src_path, excel_sheets in self._jobs:
                if is_link_like(src_path):
                    continue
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
                        file_extra=excel_import_file_extra(
                            src_path.name,
                            excel_sheets,
                            all_sheet_names=_all_sheet_names(src_path, excel_sheets),
                        ),
                        on_file_imported=tick,
                        on_file_read_error=handle_read_error,
                        conflict=self._conflict,
                        cancel_check=cancel_check,
                    )
                except ImportCancelled:
                    cancelled = True
                    break
                except Exception as e:  # noqa: BLE001
                    self.note_failure(str(e))
                    self.failed.emit(str(e))
                    return
                self.job_finished.emit(self._target_parent_id, dto)
            if cancelled:
                self.note_cancelled()
                self.interrupted.emit()
            else:
                self.note_success()
                self.all_finished.emit()


__all__ = ["LocalImportWorker", "count_import_files"]
