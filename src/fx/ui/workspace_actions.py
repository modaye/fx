"""工作空间生命周期动作：新建、切换、删除、备份导入导出。"""

from __future__ import annotations

import shutil
from collections.abc import Callable
from pathlib import Path

from PySide6.QtCore import Qt
from PySide6.QtWidgets import (
    QDialog,
    QDialogButtonBox,
    QFileDialog,
    QFormLayout,
    QInputDialog,
    QLineEdit,
    QMessageBox,
    QProgressDialog,
    QWidget,
)

from fx.constants import DEFAULT_WORKSPACE_DISPLAY_NAME
from fx.domain.dtos import WorkspaceSummaryDTO
from fx.domain.windows_filename import sanitize_windows_filename
from fx.core.workspace.registry import (
    WORKSPACE_ARCHIVE_EXTENSION,
    WORKSPACE_ARCHIVE_FILE_FILTER,
    AppPaths,
    WorkspaceRegistryService,
)
from fx.core.workspace.session import WorkspaceSession
from fx.ui.dialogs.workspace_switch_dialog import WorkspaceSwitchDialog
from fx.ui.workers.workspace_archive_worker import (
    WorkspaceExportBackupWorker,
    WorkspaceImportBackupWorker,
)

__all__ = ["WorkspaceActions"]


class WorkspaceActions:
    """把工作空间相关对话框与后台归档线程从主窗口移出。"""

    def __init__(
        self,
        *,
        parent: QWidget,
        app_paths: AppPaths,
        registry: WorkspaceRegistryService,
        session: WorkspaceSession,
        open_workspace: Callable[[str], None],
        notify: Callable[[str, int], None],
        on_settings_restored: Callable[[], None] | None = None,
        task_board=None,  # noqa: ANN001
    ) -> None:
        self._parent = parent
        self._app_paths = app_paths
        self._registry = registry
        self._session = session
        self._open_workspace = open_workspace
        self._notify = notify
        self._on_settings_restored = on_settings_restored
        self._task_board = task_board
        self._archive_task_id: str | None = None
        self._archive_worker: WorkspaceExportBackupWorker | WorkspaceImportBackupWorker | None = None

    def bind_task_board(self, task_board) -> None:  # noqa: ANN001
        """主窗口创建任务板之后再接入，避免构造顺序互相卡住。"""
        self._task_board = task_board

    def new_workspace(self) -> None:
        name, ok = QInputDialog.getText(self._parent, "新建工作空间", "显示名称:")
        if not ok or not name.strip():
            return
        dto = self._registry.create_workspace(name.strip())
        self._open_workspace(dto.id)

    def switch_workspace(self) -> None:
        items = self._registry.list_workspaces()
        dlg = WorkspaceSwitchDialog(
            items,
            current_id=self._session.workspace_id,
            parent=self._parent,
        )
        if dlg.exec() != QDialog.DialogCode.Accepted:
            return
        chosen = dlg.selected_workspace_id()
        if chosen is None:
            return
        self._open_workspace(chosen)

    def delete_current_workspace(self) -> None:
        workspace_id = self._session.workspace_id
        if workspace_id is None:
            self._notify("请先打开工作空间", 3500)
            return
        if QMessageBox.question(
            self._parent,
            "确认",
            "删除当前工作空间（磁盘目录与注册表）？",
        ) != QMessageBox.StandardButton.Yes:
            return
        blocked = getattr(self._parent, "_workspace_switch_blocked", None)
        if callable(blocked) and blocked():
            return
        confirm_external = getattr(self._parent, "_confirm_external_copies_closed", None)
        if callable(confirm_external) and not confirm_external():
            return
        document_area = getattr(self._parent, "document_area", None)
        if document_area is not None and not document_area.reset():
            return
        self._session.begin_quiesce()
        self._session.close()
        root = self._registry.delete_workspace(workspace_id)
        if root is not None and root.is_dir():
            shutil.rmtree(root, ignore_errors=True)
            if root.exists():
                self._notify(f"注册表记录已删除，但目录未清空（文件可能被占用）：{root}", 8000)
        remaining = self._registry.list_workspaces()
        if not remaining:
            created = self._registry.create_workspace(DEFAULT_WORKSPACE_DISPLAY_NAME)
            self._open_workspace(created.id)
        else:
            self._open_workspace(remaining[0].id)

    def export_backup(self) -> None:
        catalog = self._session.catalog
        summary = self._session.summary()
        if catalog is None or summary is None:
            self._notify("请先打开工作空间", 3500)
            return
        if self.is_archive_busy():
            QMessageBox.information(
                self._parent,
                "请稍候",
                "工作空间备份任务正在进行，请完成后重试。",
            )
            return
        blocked = getattr(self._parent, "_workspace_switch_blocked", None)
        if callable(blocked) and blocked():
            return
        backup_name = sanitize_windows_filename(
            f"{summary.name}备份{WORKSPACE_ARCHIVE_EXTENSION}",
            fallback=f"工作空间备份{WORKSPACE_ARCHIVE_EXTENSION}",
        )
        path, _ = QFileDialog.getSaveFileName(
            self._parent,
            "导出工作空间备份",
            str(Path.home() / backup_name),
            WORKSPACE_ARCHIVE_FILE_FILTER,
        )
        if not path:
            return
        target = Path(path)
        if target.suffix.lower() not in (".zip", WORKSPACE_ARCHIVE_EXTENSION):
            target = target.with_suffix(WORKSPACE_ARCHIVE_EXTENSION)

        progress = self._create_modal_progress(
            "导出工作空间备份",
            "正在打包工作空间备份，完成前请勿操作主界面…",
        )
        from fx.ui.portable_preferences import capture_portable_app_settings

        worker = WorkspaceExportBackupWorker(
            catalog.workspace_root,
            target,
            portable_settings=capture_portable_app_settings(self._app_paths.app_data_dir),
            parent=self._parent,
        )
        self._archive_worker = worker

        def on_ok() -> None:
            QMessageBox.information(self._parent, "完成", f"备份已保存：{target.name}")

        def on_fail(message: str) -> None:
            QMessageBox.warning(self._parent, "导出失败", message)

        self._start_archive_worker(worker, progress, on_ok, on_fail)

    def import_backup(self) -> None:
        if self.is_archive_busy():
            QMessageBox.information(
                self._parent,
                "请稍候",
                "工作空间备份任务正在进行，请完成后重试。",
            )
            return
        path, _ = QFileDialog.getOpenFileName(
            self._parent,
            "选择工作空间备份",
            str(Path.home()),
            WORKSPACE_ARCHIVE_FILE_FILTER,
        )
        if not path:
            return
        zip_path = Path(path)
        dlg = QDialog(self._parent)
        dlg.setWindowTitle("导入工作空间备份")
        form = QFormLayout(dlg)
        name_edit = QLineEdit(zip_path.stem, dlg)
        form.addRow("新工作空间名称", name_edit)
        buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel)
        form.addRow(buttons)
        buttons.accepted.connect(dlg.accept)
        buttons.rejected.connect(dlg.reject)
        if dlg.exec() != QDialog.DialogCode.Accepted:
            return
        display_name = name_edit.text().strip() or zip_path.stem

        progress = self._create_modal_progress(
            "导入工作空间备份",
            "正在解压并注册工作空间，完成前请勿操作主界面…",
        )
        worker = WorkspaceImportBackupWorker(
            self._app_paths.app_data_dir,
            zip_path,
            display_name,
            parent=self._parent,
        )
        self._archive_worker = worker

        def on_ok(dto: object) -> None:
            if not isinstance(dto, WorkspaceSummaryDTO):
                return
            snapshot = worker.portable_settings
            if snapshot is not None:
                from fx.ui.portable_preferences import apply_portable_app_settings

                apply_portable_app_settings(snapshot, self._app_paths.app_data_dir)
            self._open_workspace(dto.id)
            if snapshot is not None and self._on_settings_restored is not None:
                self._on_settings_restored()
            QMessageBox.information(self._parent, "完成", f"已创建并切换到工作空间：{dto.name}")

        def on_fail(message: str) -> None:
            QMessageBox.warning(self._parent, "导入失败", message)

        self._start_archive_worker(worker, progress, on_ok, on_fail)

    def is_archive_busy(self) -> bool:
        worker = self._archive_worker
        return worker is not None and worker.isRunning()

    def ensure_idle_for_close(self) -> bool:
        """关闭窗口前确认没有正在运行的备份线程。"""
        if not self.is_archive_busy():
            return True
        QMessageBox.information(
            self._parent,
            "请稍候",
            "工作空间导入或导出尚未结束，请等待备份进度完成后关闭程序。",
        )
        return False

    def _create_modal_progress(self, window_title: str, message: str) -> QProgressDialog:
        dlg = QProgressDialog(message, "", 0, 0, self._parent)
        dlg.setWindowTitle(window_title)
        dlg.setWindowModality(Qt.WindowModality.ApplicationModal)
        dlg.setMinimumDuration(0)
        dlg.setCancelButton(None)
        dlg.setMinimumWidth(420)
        dlg.setAutoClose(True)
        dlg.setAutoReset(True)
        return dlg

    def _start_archive_worker(
        self,
        worker: WorkspaceExportBackupWorker | WorkspaceImportBackupWorker,
        progress: QProgressDialog,
        on_ok: Callable[[object], None] | Callable[[], None],
        on_fail: Callable[[str], None],
    ) -> None:
        worker.finished_ok.connect(on_ok)  # type: ignore[arg-type]
        worker.failed.connect(on_fail)
        worker.finished.connect(lambda w=worker: self._finalize_archive_worker(w))
        worker.finished.connect(progress.close)
        progress.show()
        if self._task_board is not None:
            task_id = f"workspace-archive-{id(worker)}"
            self._archive_task_id = task_id
            self._task_board.track(
                task_id,
                name="工作空间备份",
                cancellable=False,
                workspace_bound=True,
                running=self.is_archive_busy,
                worker=worker,
            )
        worker.start()

    def _finalize_archive_worker(
        self,
        worker: WorkspaceExportBackupWorker | WorkspaceImportBackupWorker,
    ) -> None:
        if self._archive_worker is worker:
            self._archive_worker = None
        if self._task_board is not None and self._archive_task_id is not None:
            self._task_board.untrack(self._archive_task_id)
            self._archive_task_id = None
        worker.deleteLater()
