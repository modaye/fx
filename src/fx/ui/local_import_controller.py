"""把本机文件导入工作区：选落点、排队、进度和取消。

主窗口只把菜单、拖放和状态栏取消转进来，不再持有导入线程。
"""

from __future__ import annotations

import uuid
from collections.abc import Sequence
from pathlib import Path
from typing import Protocol

from PySide6.QtCore import QModelIndex
from PySide6.QtWidgets import QDialog, QFileDialog, QMessageBox, QWidget

from fx.core.document.excel.metadata import is_workbook_filename
from fx.domain.local_import import should_skip_local_import_filename
from fx.core.vfs.local_import import is_link_like
from fx.core.vfs.service import ROOT_NODE_ID
from fx.core.workspace.catalog import WorkspaceCatalog
from fx.presentation.adapters.qt_task_runtime import BackgroundTaskBoard
from fx.ui.dialogs.data_import_dialog import DataImportDialog
from fx.ui.dialogs.excel_sheet_picker import pick_excel_visible_sheets
from fx.ui.dialogs.file_access_error_dialog import FileAccessErrorDialog
from fx.ui.dialogs.local_path_picker import pick_local_files, pick_local_folders
from fx.ui.tree_model import VfsTreeModel
from fx.ui.user_preferences import read_file_conflict_strategy
from fx.presentation.adapters.qt_worker_lifecycle import stop_qthread
from fx.ui.workers.local_import_worker import LocalImportWorker

__all__ = ["LocalImportController", "import_target_folder_id"]


class LocalImportHost(Protocol):
    """导入控制器需要的窗口能力。对话框挂在 ``widget`` 上。"""

    def widget(self) -> QWidget:
        """作为文件对话框和消息框的父窗口。"""

    def workspace_catalog(self) -> WorkspaceCatalog | None:
        """当前工作区。未打开时为 None。"""

    def vfs_tree_model(self) -> VfsTreeModel | None:
        """左侧树模型，用来判断选中行是不是文件夹。"""

    def selected_tree_rows(self) -> list[QModelIndex]:
        """树里当前选中的行。"""

    def task_status_bar(self) -> object:
        """状态栏，需提供 start_task / update_task / finish_task / fail_task / show_info。"""

    def on_tree_import_finished(self, parent_id: str, result: object) -> None:
        """单个文件导入结束后刷新树。"""

    def on_tree_node_created(self, parent_id: str, child_id: str) -> None:
        """数据导入对话框直接写入后，把新节点挂到树上。"""


def import_target_folder_id(
    vfs: object | None,
    model: object | None,
    selected_rows: Sequence[object],
) -> str:
    """
    菜单和导航触发的导入落点。

    选中行里第一个文件夹作为落点。只选了文件、虚拟工作表，或没有选中行时，落到工作区根。
    """
    if vfs is None or model is None or not selected_rows:
        return ROOT_NODE_ID
    get_node = getattr(vfs, "get", None)
    sheet_at = getattr(model, "excel_sheet_from_index", None)
    node_at = getattr(model, "node_id_from_index", None)
    if not callable(get_node) or not callable(sheet_at) or not callable(node_at):
        return ROOT_NODE_ID
    for index in selected_rows:
        if sheet_at(index) is not None:
            continue
        node_id = node_at(index)
        if node_id is None:
            continue
        node = get_node(node_id)
        if node is not None and bool(getattr(node, "is_folder", False)):
            return str(node_id)
    return ROOT_NODE_ID


class LocalImportController:
    """后台导入队列。同一工作区同时只跑一个导入任务。"""

    def __init__(self, host: LocalImportHost, tasks: BackgroundTaskBoard) -> None:
        self._host = host
        self._tasks = tasks
        self._worker: LocalImportWorker | None = None
        self._task_id: str | None = None

    def target_folder_id(self) -> str:
        """工具栏、菜单、导航面板触发的导入落点。"""
        catalog = self._host.workspace_catalog()
        vfs = catalog.vfs() if catalog is not None else None
        return import_target_folder_id(vfs, self._host.vfs_tree_model(), self._host.selected_tree_rows())

    def import_files(self) -> None:
        """选择本机文件并导入到当前落点。"""
        if not self._require_workspace():
            return
        parent_id = self.target_folder_id()
        paths = pick_local_files(self._host.widget(), "选择文件（可多选）", start_dir=Path.home())
        if not paths:
            return
        jobs = self.jobs_from_paths(paths)
        if jobs:
            self.run_jobs(jobs, parent_id)

    def import_folder(self) -> None:
        """选择本机文件夹（可多选）并整棵导入到当前落点。"""
        if not self._require_workspace():
            return
        parent_id = self.target_folder_id()
        folders = pick_local_folders(self._host.widget(), "选择文件夹（可多选）", start_dir=Path.home())
        if not folders:
            return
        self.run_jobs([(folder, None) for folder in folders], parent_id)

    def import_data_files(self) -> None:
        """导入数据：Excel 整本入库并可选可见工作表，其它格式按原文件复制。"""
        catalog = self._host.workspace_catalog()
        if catalog is None:
            self._notify("请先打开工作空间", 3500)
            return
        parent_id = self.target_folder_id()
        paths, _selected_filter = QFileDialog.getOpenFileNames(
            self._host.widget(),
            "选择数据文件",
            str(Path.home()),
            "Excel (*.xlsx *.xlsm);;CSV (*.csv);;JSON (*.json);;Parquet (*.parquet);;所有文件 (*)",
        )
        if not paths:
            return
        dialog = DataImportDialog(
            [Path(path) for path in paths],
            catalog.vfs(),
            parent_id,
            parent=self._host.widget(),
        )
        if not dialog.exec():
            return
        parent_id = dialog.import_target_parent_id
        for node_id in dialog.imported_node_ids:
            self._host.on_tree_node_created(parent_id, node_id)
        self._status_bar().show_info(f"已导入 {len(dialog.imported_node_ids)} 个文件", 3500)

    def import_external_paths(self, paths: Sequence[Path], target_parent_id: str) -> None:
        """把拖入或外部传入的本机路径按「导入文件」规则加入队列。"""
        jobs = self.jobs_from_paths(paths)
        if jobs:
            self.run_jobs(jobs, target_parent_id)

    def run_jobs(self, jobs: list[tuple[Path, list[str] | None]], target_parent_id: str) -> None:
        """
        在子线程导入。状态栏显示进度。

        与工作区备份的模态导入分开：这里不阻塞界面，但同一时间不并行第二个导入。
        """
        catalog = self._host.workspace_catalog()
        if catalog is None or not jobs:
            return
        if self._worker is not None and self._worker.isRunning():
            QMessageBox.information(self._host.widget(), "请稍候", "已有导入任务正在进行。")
            return

        task_id = f"local-import-{uuid.uuid4().hex[:10]}"
        self._task_id = task_id
        self._tasks.register(task_id, self._cancel)
        self._tasks.track(
            task_id,
            name="导入本地文件",
            cancellable=True,
            workspace_bound=True,
            running=self.is_running,
        )
        status_bar = self._status_bar()
        status_bar.start_task(
            task_id,
            "导入本地文件",
            total=0,
            current=0,
            status_text="正在统计待导入文件（子线程中）…",
        )
        worker = LocalImportWorker(
            catalog.workspace_root,
            target_parent_id,
            jobs,
            conflict_strategy=read_file_conflict_strategy(),
            vfs_open=catalog.worker_open_kwargs(),
            parent=self._host.widget(),
        )
        self._worker = worker
        self._tasks.bind_worker(task_id, worker)
        worker.progress.connect(
            lambda current, total, message, tid=task_id: status_bar.update_task(
                tid,
                current=current,
                total=total,
                status_text=message,
            )
        )
        worker.job_finished.connect(self._host.on_tree_import_finished)
        worker.file_access_error.connect(self._on_file_access_error)
        worker.failed.connect(lambda message, tid=task_id: self._on_failed(tid, message))
        worker.interrupted.connect(lambda tid=task_id: self._on_interrupted(tid))
        worker.all_finished.connect(lambda tid=task_id: self._on_done(tid))
        worker.finished.connect(self._clear_worker)
        worker.start()

    def jobs_from_paths(self, paths: Sequence[Path]) -> list[tuple[Path, list[str] | None]]:
        """Excel 会弹出可见工作表选择。用户取消选择时跳过该文件。"""
        jobs: list[tuple[Path, list[str] | None]] = []
        for raw in paths:
            path = Path(raw)
            if is_link_like(path):
                continue
            path = path.resolve()
            if not path.exists():
                continue
            if path.is_file():
                if should_skip_local_import_filename(path.name):
                    continue
                excel_sheets: list[str] | None = None
                if is_workbook_filename(path.name):
                    picked = pick_excel_visible_sheets(self._host.widget(), path)
                    if picked is None:
                        continue
                    excel_sheets = picked
                jobs.append((path, excel_sheets))
            elif path.is_dir():
                jobs.append((path, None))
        return jobs

    def is_running(self) -> bool:
        """是否仍有导入线程在跑。关闭窗口前用来决定要不要先问用户。"""
        worker = self._worker
        return worker is not None and worker.isRunning()

    def stop_for_shutdown(self, *, cooperative_ms: int, terminate_wait_ms: int) -> bool:
        """退出程序时停掉导入。停不下来时保留线程，调用方应取消关闭。"""
        worker = self._worker
        if worker is None or not worker.isRunning():
            self._clear_worker()
            return True
        stopped = stop_qthread(
            worker,
            cooperative_ms=cooperative_ms,
            terminate_wait_ms=terminate_wait_ms,
            allow_terminate=True,
            runtime=self._tasks.runtime,
            task_id=self._task_id,
        )
        if stopped:
            self._clear_worker()
        return stopped

    def _cancel(self, _task_id: str) -> None:
        """协作中断导入。给足写库时间后再强制结束。线程还停不下来时保留登记，允许再点一次。"""
        worker = self._worker
        if worker is None or not worker.isRunning():
            return
        stop_qthread(
            worker,
            cooperative_ms=8000,
            terminate_wait_ms=8000,
            allow_terminate=True,
            runtime=self._tasks.runtime,
            task_id=self._task_id,
        )
        if worker.isRunning():
            return
        task_id = self._task_id
        if task_id is not None:
            self._on_interrupted(task_id)
        self._clear_worker()

    def _on_file_access_error(self, path: str, message: str) -> None:
        """文件被占用或没有权限时，在主线程询问跳过、重试或取消。"""
        worker = self._worker
        if worker is None:
            return
        dialog = FileAccessErrorDialog(path, message, self._host.widget())
        if dialog.exec() == QDialog.DialogCode.Accepted:
            worker.resolve_file_access_error(dialog.decision(), apply_all=dialog.apply_all())
        else:
            worker.resolve_file_access_error("cancel", apply_all=dialog.apply_all())

    def _on_failed(self, task_id: str, message: str) -> None:
        self._status_bar().fail_task(task_id, message)
        QMessageBox.warning(self._host.widget(), "导入失败", message)

    def _on_done(self, task_id: str) -> None:
        self._status_bar().finish_task(task_id, status_text="导入完成")
        self._notify("导入完成", 4000)

    def _on_interrupted(self, task_id: str) -> None:
        self._status_bar().fail_task(task_id, "导入已取消")
        self._notify("导入已取消", 4000)

    def _clear_worker(self) -> None:
        task_id = self._task_id
        if task_id is not None:
            self._tasks.unregister(task_id)
        self._worker = None
        self._task_id = None

    def _require_workspace(self) -> bool:
        if self._host.workspace_catalog() is not None:
            return True
        self._notify("请先打开工作空间", 3500)
        return False

    def _notify(self, message: str, timeout_ms: int) -> None:
        show = getattr(self._status_bar(), "show_info", None)
        if callable(show):
            show(message, timeout_ms)

    def _status_bar(self) -> object:
        return self._host.task_status_bar()
