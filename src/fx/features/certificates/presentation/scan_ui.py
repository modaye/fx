"""证件有效期扫描的 UI 编排：进度对话框、任务中心上报与结果提示。

业务流程与「Word 文件校验」保持一致，只是执行体换成后台线程 + OCR。
"""

from __future__ import annotations

import uuid
from pathlib import Path

from PySide6.QtCore import QObject
from PySide6.QtWidgets import QFileDialog, QMessageBox, QProgressDialog, QWidget
from loguru import logger

from fx.features.certificates.domain.scan_result import CertScanTaskResult
from fx.ui.components.status_bar import AppStatusBar
from fx.ui.generation_task_center import GenerationTaskCenter
from fx.ui.signals import AppSignals
from fx.ui.local_output_reveal import collect_local_output_paths, reveal_local_outputs
from fx.ui.user_preferences import (
    read_cert_result_reveal_in_explorer,
    read_cert_scan_include_docx_images,
)
from fx.ui.task_worker import request_worker_cancel
from fx.ui.worker_lifecycle import stop_qthread
from fx.features.certificates.presentation.scan_worker import CertScanWorker
from fx_certscan.rules import RuleSet

__all__ = [
    "CertScanController",
    "run_cert_scan_for_folder",
    "run_cert_scan_for_local_folder",
]

_TASK_LABEL = "证件有效期扫描"
_RECORD_KIND = "cert_scan"
_SHUTDOWN_WAIT_MS = 15_000


def _build_controller(host) -> CertScanController | None:  # noqa: ANN001
    """从宿主取出扫描控制器；宿主未提供时返回 ``None``。"""
    controller = getattr(host, "cert_scan_controller", None)
    if callable(controller):
        controller = controller()
    return controller if isinstance(controller, CertScanController) else None


def run_cert_scan_for_folder(
    host,
    vfs,
    folder_id: str,
    *,
    include_docx_images: bool | None = None,
) -> None:  # noqa: ANN001
    """
    对指定文件夹子树执行证件有效期扫描（右键菜单入口）。

    宿主（:class:`~fx.ui.main_window.MainWindow`）需提供：
    ``cert_scan_controller``、``workspace_root()``、``widget()``，
    以及任务中心使用的 ``vfs_node_display_path``。

    Args:
        host: 主窗口。
        vfs: 当前工作区文件服务。
        folder_id: 起始文件夹节点 id。
        include_docx_images: 是否扫描 Word 文档内嵌图片；``None`` 表示读取用户设置
            （默认开启）。
    """
    controller = _build_controller(host)
    if controller is None:
        QMessageBox.warning(host, _TASK_LABEL, "当前环境不支持证件扫描（缺少扫描控制器）。")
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

    include_docx = (
        read_cert_scan_include_docx_images()
        if include_docx_images is None
        else include_docx_images
    )

    catalog = host.workspace_catalog() if hasattr(host, "workspace_catalog") else None
    controller.start(
        parent=host.widget(),
        workspace_root=workspace_root,
        folder_id=folder_id,
        folder_label=folder_label,
        include_docx_images=include_docx,
        vfs_open=None if catalog is None else catalog.worker_open_kwargs(),
    )


def run_cert_scan_for_local_folder(host) -> None:  # noqa: ANN001
    """
    导航面板入口：让用户选一个本机文件夹，检查其中证件的有效期。

    不要求已经打开工作空间。结果 Excel 写到该文件夹同级的「证件扫描结果」。
    """
    controller = _build_controller(host)
    parent = host.widget() if hasattr(host, "widget") else host
    if controller is None:
        QMessageBox.warning(parent, _TASK_LABEL, "当前环境不支持证件扫描（缺少扫描控制器）。")
        return
    if controller.is_running():
        QMessageBox.information(parent, _TASK_LABEL, "已有扫描任务正在进行，请等待完成。")
        return
    chosen = QFileDialog.getExistingDirectory(parent, "选择要检查证件有效期的文件夹", str(Path.home()))
    if not chosen:
        return
    controller.start_local(parent=parent, folder=Path(chosen))


class CertScanController(QObject):
    """
    管理一次证件扫描的完整生命周期：登记任务 → 后台扫描 → 收尾提示。

    同一时间只允许一个扫描任务，避免多个 OCR 子进程争抢资源。
    """

    def __init__(
        self,
        *,
        status_bar: AppStatusBar,
        signals: AppSignals,
        task_center: GenerationTaskCenter,
        run_rules_provider,
        refresh_host=None,
        task_board=None,  # noqa: ANN001
    ) -> None:  # noqa: ANN001
        super().__init__()
        self._status_bar = status_bar
        self._signals = signals
        self._task_center = task_center
        self._run_rules_provider = run_rules_provider
        self._refresh_host = refresh_host
        self._task_board = task_board
        self._workspace_bound = False
        self._worker: CertScanWorker | None = None
        self._dialog: QProgressDialog | None = None
        self._task_id: str | None = None
        self._folder_label = ""

    # -- 对外入口 ---------------------------------------------------------- #

    def is_running(self) -> bool:
        return self._worker is not None and self._worker.isRunning()

    def stop_for_shutdown(self, *, cooperative_ms: int = _SHUTDOWN_WAIT_MS) -> bool:
        """
        关窗时协作停止当前扫描。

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
        include_docx_images: bool | None = None,
        vfs_open: dict[str, object] | None = None,
    ) -> bool:  # noqa: ANN001
        """
        启动扫描。

        Args:
            include_docx_images: 是否扫描 Word 文档内嵌图片；``None`` 时读用户设置。

        Returns:
            ``True`` 表示已启动；``False`` 表示已有任务在跑（已提示用户）。
        """
        if self.is_running():
            QMessageBox.information(parent, _TASK_LABEL, "已有扫描任务正在进行，请等待完成。")
            return False

        rule_set: RuleSet = self._run_rules_provider()
        include_docx = (
            read_cert_scan_include_docx_images()
            if include_docx_images is None
            else include_docx_images
        )
        self._folder_label = folder_label
        self._task_id = str(uuid.uuid4())
        self._workspace_bound = True

        dialog = QProgressDialog(
            "正在准备扫描…" if include_docx else "正在识别证件图片…",
            "取消",
            0,
            0,
            parent,
        )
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
        rec = self._task_center.get_record(self._task_id)
        if rec is not None:
            rec.task_kind = _RECORD_KIND

        worker = CertScanWorker(
            workspace_root,
            folder_id,
            rule_set,
            include_docx_images=include_docx,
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

    def start_local(
        self,
        *,
        parent: QWidget,
        folder: Path,
        include_docx_images: bool | None = None,
    ) -> bool:
        """
        扫描本机文件夹。不打开工作区。

        Returns:
            ``True`` 表示已启动；已有任务在跑时返回 ``False``。
        """
        from fx.features.certificates.presentation.local_workers import CertLocalScanWorker

        if self.is_running():
            QMessageBox.information(parent, _TASK_LABEL, "已有扫描任务正在进行，请等待完成。")
            return False

        include_docx = (
            read_cert_scan_include_docx_images()
            if include_docx_images is None
            else include_docx_images
        )
        self._folder_label = str(folder)
        self._task_id = str(uuid.uuid4())
        self._workspace_bound = False
        self._open_progress(parent, "正在准备扫描…" if include_docx else "正在识别证件图片…")
        self._status_bar.start_task(
            self._task_id, _TASK_LABEL, total=0, current=0, status_text="准备…"
        )
        self._signals.generation_task_started.emit(self._task_id, _TASK_LABEL, folder.name, 0)
        record = self._task_center.get_record(self._task_id)
        if record is not None:
            record.task_kind = _RECORD_KIND

        worker = CertLocalScanWorker(
            folder,
            self._run_rules_provider(),
            include_docx=include_docx,
            parent=self,
        )
        worker.progress.connect(self._on_progress)
        worker.finished_with_result.connect(self._on_finished)
        worker.failed.connect(self._on_failed)
        worker.finished.connect(self._on_thread_finished)
        if self._dialog is not None:
            self._dialog.canceled.connect(lambda current=worker: request_worker_cancel(current))
        self._worker = worker
        self._track_active_task()
        worker.start()
        return True

    # -- 内部回调 ---------------------------------------------------------- #

    def _on_progress(self, done: int, total: int, name: str) -> None:
        if self._task_id is None:
            return
        if self._dialog is not None:
            if self._dialog.maximum() != total:
                self._dialog.setMaximum(max(1, total))
            self._dialog.setValue(done)
            self._dialog.setLabelText(f"正在识别：{name}")
        self._status_bar.update_task(
            self._task_id, current=done, total=total, status_text=name
        )
        self._signals.generation_task_progress.emit(self._task_id, done, total, name)

    def _on_finished(self, result: CertScanTaskResult) -> None:
        self._close_dialog()
        task_id = self._task_id
        if task_id is None:
            return

        # 报告是扫描过程中新建的 VFS 节点，必须刷新其父目录，否则树里看不到
        refresh_ids = [
            item
            for item in (result.report_container_id, result.report_parent_id)
            if item
        ]
        if refresh_ids:
            refresh = getattr(
                self._refresh_host, "resync_tree_folders_for_ids", None
            )
            if callable(refresh):
                refresh(refresh_ids)
            else:
                logger.debug("宿主未提供 resync_tree_folders_for_ids，跳过树刷新")

        summary = result.summary_text()
        self._status_bar.finish_task(
            task_id,
            status_text=summary,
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

    def _reveal_local_result(self, result: CertScanTaskResult) -> None:
        """导航面板写到本机的报告，完成后按设置在资源管理器中选中。"""
        if not read_cert_result_reveal_in_explorer():
            return
        reveal_local_outputs(collect_local_output_paths(result))

    def _notify(self, result: CertScanTaskResult) -> None:
        """结果提示：无图片时说明原因，否则给出统计与报告位置。"""
        if result.total == 0:
            QMessageBox.information(
                self._dialog_parent(),
                _TASK_LABEL,
                "当前文件夹子树中没有可识别的图片或 Word 文档"
                "（支持 jpg/png/bmp/tif/webp/gif；勾选后还会检查 Word 的正文、表格和插入的图片）。",
            )
            return

        lines = [
            f"已扫描 {result.processed} / {result.total} 项。",
        ]
        if result.docx_file_count:
            image_note = (
                f"，含 {result.docx_image_count} 张内嵌图片"
                if result.docx_image_count
                else ""
            )
            lines.append(
                f"其中 Word 文档 {result.docx_file_count} 份"
                f"（正文、表格与图片合并判定{image_note}）。"
            )
        lines += [
            f"已过期：{result.expired_count}",
            f"即将过期：{result.urgent_count}",
            f"有效：{result.valid_count}",
        ]
        if result.not_qualified_count:
            lines.append(f"不合格：{result.not_qualified_count}")
        if result.needs_review_count:
            lines.append(f"待核对：{result.needs_review_count}")
        if result.permanent_count:
            lines.append(f"永久有效：{result.permanent_count}")
        if result.unrecognized_count:
            lines.append(f"未识别：{result.unrecognized_count}")
        if result.error_count:
            lines.append(f"识别失败：{result.error_count}")
        if result.report_display_path:
            lines.append(f"\n报告已生成：{result.report_display_path}")
        if result.bad_count > 0:
            lines.append("\n需处理项的明细已写入「任务中心」，可在下方逐条查看。")

        QMessageBox.information(self._dialog_parent(), _TASK_LABEL, "\n".join(lines))

    def _open_progress(self, parent: QWidget, label: str) -> None:
        """弹出不可自动关闭的进度框，取消按钮由调用方接到工作线程。"""
        dialog = QProgressDialog(label, "取消", 0, 0, parent)
        dialog.setWindowTitle(_TASK_LABEL)
        dialog.setMinimumDuration(0)
        dialog.setAutoClose(False)
        dialog.setAutoReset(False)
        dialog.show()
        self._dialog = dialog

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
