"""工作空间备份导出 / 导入：在子线程执行磁盘与注册表操作，供主窗口模态进度条接入。"""

from __future__ import annotations

from pathlib import Path

from PySide6.QtCore import QObject, QThread, Signal

from fx.core.settings.portable_app_settings import PortableAppSettings
from fx.core.workspace.registry import import_workspace_from_zip, export_workspace_to_zip
from fx.presentation.adapters.qt_task_worker import TaskBoundMixin


class WorkspaceExportBackupWorker(QThread, TaskBoundMixin):
    """
    将当前工作空间目录打包为 ZIP 字节流（默认扩展名 ``.tplx``，与 ``.zip`` 等价）。

    与 :func:`~fx.core.workspace.registry.export_workspace_to_zip` 对应；
    须在展示模态进度时使用，避免阻塞 UI 消息泵。
    """

    finished_ok = Signal()
    failed = Signal(str)

    def __init__(
        self,
        workspace_root: Path,
        zip_path: Path,
        *,
        portable_settings: PortableAppSettings | None = None,
        parent: QObject | None = None,
    ) -> None:
        super().__init__(parent)
        self._workspace_root = workspace_root.resolve()
        self._zip_path = zip_path
        self._portable_settings = portable_settings

    def run(self) -> None:  # type: ignore[override]
        try:
            if self.is_cancel_requested():
                self.note_cancelled()
                return
            export_workspace_to_zip(
                self._workspace_root,
                self._zip_path,
                portable_settings=self._portable_settings,
            )
            self.note_success()
            self.finished_ok.emit()
        except Exception as e:  # noqa: BLE001
            self.note_failure(str(e))
            self.failed.emit(str(e))


class WorkspaceImportBackupWorker(QThread, TaskBoundMixin):
    """从备份 zip 注册新工作空间（服务内部自建 registry 会话）。"""

    finished_ok = Signal(object)
    """成功时发出 :class:`~fx.domain.dtos.WorkspaceSummaryDTO`。"""

    failed = Signal(str)

    def __init__(
        self,
        app_data_dir: Path,
        zip_path: Path,
        display_name: str,
        *,
        parent: QObject | None = None,
    ) -> None:
        super().__init__(parent)
        self._app_data_dir = app_data_dir.resolve()
        self._zip_path = zip_path.resolve()
        self._display_name = display_name
        self.portable_settings: PortableAppSettings | None = None

    def run(self) -> None:  # type: ignore[override]
        try:
            if self.is_cancel_requested():
                self.note_cancelled()
                return
            # 配置写回放到界面线程：QSettings 不在这个工作线程里改。
            holder: list[PortableAppSettings] = []
            dto = import_workspace_from_zip(
                self._app_data_dir,
                self._zip_path,
                self._display_name,
                portable_settings_out=holder,
            )
            self.portable_settings = holder[0] if holder else None
            self.note_success(dto)
            self.finished_ok.emit(dto)
        except Exception as e:  # noqa: BLE001
            self.note_failure(str(e))
            self.failed.emit(str(e))


__all__ = ["WorkspaceExportBackupWorker", "WorkspaceImportBackupWorker"]
