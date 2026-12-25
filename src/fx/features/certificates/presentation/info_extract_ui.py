"""「提取证件信息」的 UI 编排：进度对话框、任务中心上报与结果提示。

与「检查证件有效期」并列的独立功能：入口、worker、结果类型都独立，
用户可以在同一次会话里先查有效期、再单独跑一次信息提取，互不干扰。
"""

from __future__ import annotations

import uuid
from datetime import datetime
from pathlib import Path

from loguru import logger
from PySide6.QtCore import QObject
from PySide6.QtWidgets import QFileDialog, QMessageBox, QProgressDialog, QWidget

from fx.features.certificates.application.info_extract import CertInfoExtractOptions
from fx.features.certificates.domain.info_extract_result import CertInfoExtractResult
from fx.ui.components.status_bar import AppStatusBar
from fx.ui.local_output_reveal import collect_local_output_paths, reveal_local_outputs
from fx.ui.user_preferences import read_cert_result_reveal_in_explorer
from fx.ui.dialogs.cert_field_rule_editor import load_cert_field_rules
from fx.ui.dialogs.cert_profile_settings_dialog import profiles_file_path
from fx.ui.generation_task_center import GenerationTaskCenter
from fx.ui.signals import AppSignals
from fx.ui.task_worker import request_worker_cancel
from fx.ui.worker_lifecycle import stop_qthread
from fx.features.certificates.presentation.info_extract_worker import CertInfoExtractWorker
from fx_certscan.cert_profile import ProfileSet, load_profiles
from fx_certscan.rules import RuleSet

__all__ = [
    "CertInfoExtractController",
    "load_cert_profiles",
    "profiles_file_path",
    "run_cert_info_extract_for_folder",
    "run_cert_info_extract_for_local_folder",
]

_TASK_LABEL = "提取证件信息"
_RECORD_KIND = "cert_info_extract"
_SHUTDOWN_WAIT_MS = 15_000


def load_cert_profiles() -> ProfileSet:
    """读取当前生效的证件类型档案；缺失或损坏时退回内置默认。"""
    return load_profiles(profiles_file_path())


def _build_controller(host) -> CertInfoExtractController | None:  # noqa: ANN001
    """从宿主取出提取控制器；宿主未提供时返回 ``None``。"""
    controller = getattr(host, "cert_info_extract_controller", None)
    if callable(controller):
        controller = controller()
    return controller if isinstance(controller, CertInfoExtractController) else None


def run_cert_info_extract_for_folder(
    host,
    vfs,
    folder_id: str,
) -> None:  # noqa: ANN001
    """
    对指定文件夹子树提取证件信息（右键菜单入口）。

    宿主（:class:`~fx.ui.main_window.MainWindow`）需提供
    ``cert_info_extract_controller``、``workspace_root()``、``widget()``，
    以及任务中心使用的 ``vfs_node_display_path``。
    """
    controller = _build_controller(host)
    if controller is None:
        QMessageBox.warning(
            host, _TASK_LABEL, "当前环境不支持证件信息提取（缺少控制器）。"
        )
        return

    workspace_root = host.workspace_root()
    if workspace_root is None:
        QMessageBox.warning(host, _TASK_LABEL, "请先打开工作空间。")
        return

    folder = vfs.get(folder_id)
    if folder is None:
        QMessageBox.warning(host, _TASK_LABEL, "找不到该文件夹。")
        return

    folder_label = GenerationTaskCenter.vfs_node_display_path(vfs, folder_id) or folder.name

    catalog = host.workspace_catalog() if hasattr(host, "workspace_catalog") else None
    controller.start(
        parent=host.widget(),
        workspace_root=workspace_root,
        folder_id=folder_id,
        folder_label=folder_label,
        vfs_open=None if catalog is None else catalog.worker_open_kwargs(),
    )


def run_cert_info_extract_for_local_folder(host) -> None:  # noqa: ANN001
    """
    导航面板入口：选择本机文件夹，按证件类型抽出字段。

    不要求已经打开工作空间。Excel 写到该文件夹同级的「证件扫描结果」。
    """
    controller = _build_controller(host)
    parent = host.widget() if hasattr(host, "widget") else host
    if controller is None:
        QMessageBox.warning(parent, _TASK_LABEL, "当前环境不支持证件信息提取（缺少控制器）。")
        return
    if controller.is_running():
        QMessageBox.information(parent, _TASK_LABEL, "已有证件信息提取任务正在进行，请等待完成。")
        return
    chosen = QFileDialog.getExistingDirectory(parent, "选择要提取证件信息的文件夹", str(Path.home()))
    if not chosen:
        return
    controller.start_local(parent=parent, folder=Path(chosen))


class CertInfoExtractController(QObject):
    """
    管理一次证件信息提取的完整生命周期：登记任务 → 后台提取 → 收尾提示。

    同一时间只允许一个提取任务，避免多个 OCR 子进程争抢资源。
    """

    def __init__(
        self,
        *,
        status_bar: AppStatusBar,
        signals: AppSignals,
        task_center: GenerationTaskCenter,
        profiles_provider=load_cert_profiles,
        field_rules_provider=load_cert_field_rules,
        run_rules_provider=None,
        refresh_host=None,
        task_board=None,  # noqa: ANN001
    ) -> None:  # noqa: ANN001
        super().__init__()
        self._status_bar = status_bar
        self._signals = signals
        self._task_center = task_center
        self._profiles_provider = profiles_provider
        self._field_rules_provider = field_rules_provider
        self._run_rules_provider = run_rules_provider
        self._refresh_host = refresh_host
        self._task_board = task_board
        self._workspace_bound = False
        self._worker: CertInfoExtractWorker | None = None
        self._dialog: QProgressDialog | None = None
        self._task_id: str | None = None

    # -- 对外入口 ---------------------------------------------------------- #

    def is_running(self) -> bool:
        return self._worker is not None and self._worker.isRunning()

    def stop_for_shutdown(self, *, cooperative_ms: int = _SHUTDOWN_WAIT_MS) -> bool:
        """
        关窗时协作停止当前提取。

        只请求中断并等待线程自己收尾，不强制终止 OCR 线程。
        线程仍在运行时返回 ``False``，调用方应取消关闭。
        """
        worker = self._worker
        if worker is None or not worker.isRunning():
            self._close_dialog()
            return True
        stopped = stop_qthread(
            worker,
            cooperative_ms=cooperative_ms,
            terminate_wait_ms=0,
            allow_terminate=False,
            runtime=None if self._task_board is None else self._task_board.runtime,
            task_id=self._task_id,
        )
        if stopped:
            self._close_dialog()
        return stopped

    def start(
        self,
        *,
        parent: QWidget,
        workspace_root: Path,
        folder_id: str,
        folder_label: str,
        profile_set: ProfileSet | None = None,
        vfs_open: dict[str, object] | None = None,
    ) -> bool:  # noqa: ANN001
        """
        启动提取。

        Returns:
            ``True`` 表示已启动；``False`` 表示已有任务在跑（已提示用户）。
        """
        if self.is_running():
            QMessageBox.information(
                parent, _TASK_LABEL, "已有证件信息提取任务正在进行，请等待完成。"
            )
            return False

        profiles = profile_set or self._profiles_provider()
        rule_set: RuleSet | None = (
            self._run_rules_provider() if callable(self._run_rules_provider) else None
        )
        options = CertInfoExtractOptions(stamp=datetime.now().strftime("%Y%m%d_%H%M%S"))

        self._task_id = str(uuid.uuid4())
        self._workspace_bound = True
        dialog = QProgressDialog("正在准备提取…", "取消", 0, 0, parent)
        dialog.setWindowTitle(_TASK_LABEL)
        dialog.setMinimumDuration(0)
        dialog.setAutoClose(False)
        dialog.setAutoReset(False)
        dialog.show()
        self._dialog = dialog

        self._status_bar.start_task(
            self._task_id, _TASK_LABEL, total=0, current=0, status_text="准备…"
        )
        self._signals.generation_task_started.emit(
            self._task_id, _TASK_LABEL, folder_label, 0
        )
        record = self._task_center.get_record(self._task_id)
        if record is not None:
            record.task_kind = _RECORD_KIND

        worker = CertInfoExtractWorker(
            workspace_root,
            folder_id,
            profiles,
            rule_set=rule_set,
            field_registry=self._field_registry(),
            options=options,
            vfs_open=vfs_open,
            parent=self,
        )
        worker.progress.connect(self._on_progress)
        worker.finished_with_result.connect(self._on_finished)
        worker.failed.connect(self._on_failed)
        worker.finished.connect(self._on_thread_finished)
        dialog.canceled.connect(lambda current=worker: request_worker_cancel(current))
        self._worker = worker
        self._track_active_task()
        worker.start()
        return True

    def start_local(self, *, parent: QWidget, folder: Path) -> bool:
        """提取本机文件夹里的证件信息。不打开工作区。"""
        from fx.features.certificates.presentation.local_workers import CertLocalInfoWorker

        if self.is_running():
            QMessageBox.information(
                parent, _TASK_LABEL, "已有证件信息提取任务正在进行，请等待完成。"
            )
            return False

        profiles = self._profiles_provider()
        rule_set: RuleSet | None = (
            self._run_rules_provider() if callable(self._run_rules_provider) else None
        )
        self._task_id = str(uuid.uuid4())
        self._workspace_bound = False
        dialog = QProgressDialog("正在准备提取…", "取消", 0, 0, parent)
        dialog.setWindowTitle(_TASK_LABEL)
        dialog.setMinimumDuration(0)
        dialog.setAutoClose(False)
        dialog.setAutoReset(False)
        dialog.show()
        self._dialog = dialog

        self._status_bar.start_task(
            self._task_id, _TASK_LABEL, total=0, current=0, status_text="准备…"
        )
        self._signals.generation_task_started.emit(self._task_id, _TASK_LABEL, folder.name, 0)
        record = self._task_center.get_record(self._task_id)
        if record is not None:
            record.task_kind = _RECORD_KIND

        worker = CertLocalInfoWorker(
            folder,
            profiles,
            rule_set=rule_set,
            field_registry=self._field_registry(),
            parent=self,
        )
        worker.progress.connect(self._on_progress)
        worker.finished_with_result.connect(self._on_finished)
        worker.failed.connect(self._on_failed)
        worker.finished.connect(self._on_thread_finished)
        dialog.canceled.connect(lambda current=worker: request_worker_cancel(current))
        self._worker = worker
        self._track_active_task()
        worker.start()
        return True

    def _field_registry(self):  # noqa: ANN202
        """当前生效的字段提取规则；读取失败时退回内置表。"""
        provider = self._field_rules_provider
        rules = provider() if callable(provider) else None
        if rules is None:
            return None
        return rules.as_registry()

    # -- 内部回调 ---------------------------------------------------------- #

    def _on_progress(self, done: int, total: int, name: str) -> None:
        if self._task_id is None:
            return
        if self._dialog is not None:
            if self._dialog.maximum() != total:
                self._dialog.setMaximum(max(1, total))
            self._dialog.setValue(done)
            self._dialog.setLabelText(f"正在提取：{name}")
        self._status_bar.update_task(
            self._task_id, current=done, total=total, status_text=name
        )
        self._signals.generation_task_progress.emit(self._task_id, done, total, name)

    def _on_finished(self, result: CertInfoExtractResult) -> None:
        self._close_dialog()
        task_id = self._task_id
        if task_id is None:
            return

        # 信息表是过程中新建的 VFS 节点，必须刷新其父目录，否则树里看不到
        parents = {item.parent_id for item in result.info_files if item.parent_id}
        if result.output_container_id:
            parents.add(result.output_container_id)
        if parents:
            refresh = getattr(self._refresh_host, "resync_tree_folders_for_ids", None)
            if callable(refresh):
                refresh(sorted(parents))
            else:
                logger.debug("宿主未提供 resync_tree_folders_for_ids，跳过树刷新")

        self._status_bar.finish_task(
            task_id,
            status_text=result.summary_text(),
            current=result.processed,
            total=result.total,
        )
        self._signals.generation_task_finished.emit(task_id, result)
        self._reveal_local_result(result)
        self._notify(result)

    def _on_failed(self, message: str) -> None:
        self._close_dialog()
        task_id = self._task_id
        if task_id is not None:
            self._status_bar.fail_task(task_id, message)
            self._signals.generation_task_failed.emit(task_id, message)
        QMessageBox.warning(self._dialog_parent(), _TASK_LABEL, message)

    def _on_thread_finished(self) -> None:
        self._untrack_active_task()
        self._worker = None
        self._task_id = None

    def _track_active_task(self) -> None:
        if self._task_board is None or self._task_id is None:
            return
        self._task_board.register(self._task_id, lambda _task_id: self.stop_for_shutdown())
        self._task_board.track(
            self._task_id,
            name=_TASK_LABEL,
            cancellable=True,
            workspace_bound=self._workspace_bound,
            running=self.is_running,
            worker=self._worker,
        )

    def _untrack_active_task(self) -> None:
        if self._task_board is None or self._task_id is None:
            return
        self._task_board.unregister(self._task_id)

    # -- 辅助 -------------------------------------------------------------- #

    def _reveal_local_result(self, result: CertInfoExtractResult) -> None:
        """导航面板写到本机的信息表，完成后按设置在资源管理器中选中。"""
        if not read_cert_result_reveal_in_explorer():
            return
        reveal_local_outputs(collect_local_output_paths(result))

    def _notify(self, result: CertInfoExtractResult) -> None:
        """结果提示：列出生成的文件与行数，并说明未抽到字段的材料。"""
        parent = self._dialog_parent()
        if result.total == 0:
            QMessageBox.information(
                parent,
                _TASK_LABEL,
                "当前文件夹子树中没有可处理的图片或 Word 文档"
                "（支持 jpg/png/bmp/tif/webp/gif；Word 会连同内嵌图片一起提取）。",
            )
            return

        lines = [f"已处理 {result.processed} / {result.total} 项。"]
        if result.info_files:
            where = result.output_location or "证件扫描结果"
            lines.append(f"\n已生成 {result.file_count} 个信息表，保存在「{where}」：")
            for item in result.info_files:
                lines.append(f"　· {item.file_name}（{item.type_name}，{item.row_count} 行）")
        else:
            lines.append("\n没有生成信息表：本次没有抽到任何可用字段。")
        if result.empty_count:
            lines.append(
                f"\n有 {result.empty_count} 份材料未抽到字段，"
                "可在「任务中心」逐条查看并回原件核对。"
            )
        if result.unrecognized_count:
            lines.append(f"有 {result.unrecognized_count} 份未识别到文字。")
        if result.error_count:
            lines.append(f"有 {result.error_count} 份处理失败。")
        lines.append(
            "\n表中的空单元格表示 OCR 未读出该字段；这些表可直接复制进数据源。"
        )
        if result.bad_count:
            lines.append("需要核对的明细已写入「任务中心」。")

        QMessageBox.information(parent, _TASK_LABEL, "\n".join(lines))

    def _close_dialog(self) -> None:
        dialog = self._dialog
        self._dialog = None
        if dialog is None:
            return
        try:
            dialog.reset()
            dialog.close()
        except RuntimeError:  # 父窗口可能已销毁
            logger.debug("进度对话框已失效，跳过关闭")

    def _dialog_parent(self) -> QWidget | None:
        dialog = self._dialog
        if dialog is not None:
            return dialog.parentWidget()
        return None
