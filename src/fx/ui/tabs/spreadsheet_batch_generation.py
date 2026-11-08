"""表格页上的批量生成 Word，以及生成前的模板标记校验。"""

from __future__ import annotations

import uuid
from pathlib import Path
from typing import Protocol

from PySide6.QtCore import QEventLoop, Qt
from PySide6.QtGui import QFontMetrics
from PySide6.QtWidgets import QApplication, QDialog, QMessageBox, QPushButton, QWidget

from fx.domain.template_generation import (
    OUTPUT_FILENAME_COLUMN,
    TEMPLATE_FILE_COLUMNS,
    pick_output_filename_column,
    pick_template_column,
)
from fx.services.batch_docx.output import planned_output_collides_existing_file
from fx.services.batch_docx.paths import TEMPLATE_SUFFIXES_TUPLE
from fx.services.batch_docx.service import BatchDocxBatchResult
from fx.services.external_edit import format_external_copy_notice
from fx.services.template_marker_validation import TemplateMarkerValidationResult
from fx.services.virtual_fs import VirtualFsService
from fx.ui.dialogs.batch_docx_conflict_dialog import BatchDocxConflictStrategyDialog
from fx.ui.components.status_bar import AppStatusBar
from fx.ui.dialogs.copyable_text_result_dialog import CopyableTextResultDialog
from fx.ui.host_shell import HostShell
from fx.ui.signals import AppSignals
from fx.ui.user_preferences import read_file_conflict_strategy
from fx.ui.workers.batch_docx_generation_worker import BatchDocxGenerationWorker
from fx.ui.workers.template_marker_validation_worker import (
    TemplateMarkerValidationWorker,
)

__all__ = ["SpreadsheetBatchGenerationController"]


class BatchGenerationSheet(Protocol):
    """批量生成从表格页读取勾选行、工作区和任务信号。"""

    @property
    def node_id(self) -> str:
        """数据文件节点 id。"""

    @property
    def file_name(self) -> str:
        """数据文件名，用于任务标题。"""

    @property
    def file_format(self) -> str:
        """数据文件扩展名。生成时交给 worker 判断读取方式。"""

    @property
    def vfs(self) -> VirtualFsService:
        """查找模板和写入生成结果的工作区。"""

    def anchor(self) -> QWidget:
        """对话框父控件，也是 worker 的 Qt 父对象。"""

    def feature_host(self) -> HostShell:
        """主窗口。用来刷新树和读取任务中心。"""

    def task_status_bar(self) -> AppStatusBar:
        """状态栏进度。"""

    def preview_signals(self) -> AppSignals:
        """应用信号。用来通知任务中心。"""

    def rows_still_loading(self) -> bool:
        """整表还在后台加载时不允许生成。"""

    def checked_source_rows(self) -> list[int]:
        """勾选的源模型行。"""

    def preview_dataframe(self) -> object:
        """当前表。调用方会 ``copy()`` 再交给 worker。"""

    def preview_column_names(self) -> list[str]:
        """列名，用来判断有没有模板列和保存文件名列。"""

    def source_sha256(self) -> str:
        """打开时的字节摘要。生成前用来发现文件已被外部改过。"""

    def active_sheet_name(self) -> str:
        """传给 worker 的工作表名。"""

    def generation_sheet_label(self) -> str:
        """按钮和任务标题里的表名。没有表名时用文件名主干。"""

    def workspace_root(self) -> Path | None:
        """工作区根目录。解析不到时不能生成。"""

    def output_parent_id(self) -> str:
        """生成文件默认落在数据文件所在目录。"""

    def emit_status(self, message: str, timeout_ms: int) -> None:
        """状态栏短消息。"""

    def update_preview_status(self) -> None:
        """刷新表格底部的行数、勾选数。"""

    def font(self) -> object:
        """用来把生成按钮文字截到固定宽度。"""


class SpreadsheetBatchGenerationController:
    """持有生成和校验两条线程，并按列名显示或隐藏工具栏按钮。"""

    def __init__(
        self,
        sheet: BatchGenerationSheet,
        generate_button: QPushButton,
        validate_button: QPushButton,
    ) -> None:
        self._sheet = sheet
        self._generate_button = generate_button
        self._validate_button = validate_button
        self._template_column: str | None = None
        self._output_column: str | None = None
        self._batch_worker: BatchDocxGenerationWorker | None = None
        self._batch_task_id: str | None = None
        self._validate_worker: TemplateMarkerValidationWorker | None = None
        self._validate_task_id: str | None = None
        generate_button.clicked.connect(self.start)
        validate_button.clicked.connect(self.validate)

    def is_batch_running(self) -> bool:
        worker = self._batch_worker
        return worker is not None and worker.isRunning()

    def refresh_actions(self) -> None:
        """按当前列决定是否显示「生成文档」和「校验模板标记」。"""
        sheet = self._sheet
        frame = sheet.preview_dataframe()
        if frame.empty:
            self._generate_button.setVisible(False)
            self._validate_button.setVisible(False)
            sheet.update_preview_status()
            return
        columns = sheet.preview_column_names()
        self._template_column = pick_template_column(columns)
        self._output_column = pick_output_filename_column(columns)
        has_template = self._template_column is not None
        has_save_name = any(str(column).strip() == OUTPUT_FILENAME_COLUMN for column in columns)
        can_generate = has_template and has_save_name
        self._generate_button.setVisible(can_generate)
        self._validate_button.setVisible(can_generate)
        label = f"生成{sheet.generation_sheet_label()}文档"
        if can_generate:
            enabled = not sheet.rows_still_loading()
            self._generate_button.setEnabled(enabled)
            self._validate_button.setEnabled(enabled)
            metrics = QFontMetrics(sheet.font())
            self._generate_button.setText(
                metrics.elidedText(label, Qt.TextElideMode.ElideRight, 180)
            )
            template_names = "、".join(TEMPLATE_FILE_COLUMNS)
            supported = "、".join(TEMPLATE_SUFFIXES_TUPLE)
            self._generate_button.setToolTip(
                f"{label}\n\n"
                f"需含「{template_names}」与「{OUTPUT_FILENAME_COLUMN}」列；"
                f"模板支持 {supported} 格式；"
                "生成结果默认落在数据文件所在目录。"
            )
            self._validate_button.setToolTip(
                "校验勾选行模板中的占位符是否都能对上数据表列名；"
                f"需含「{template_names}」与「{OUTPUT_FILENAME_COLUMN}」列。结果写入任务中心。"
            )
        elif not frame.empty:
            missing: list[str] = []
            if not has_template:
                missing.append("/".join(TEMPLATE_FILE_COLUMNS))
            if not has_save_name:
                missing.append(OUTPUT_FILENAME_COLUMN)
            sheet.emit_status(f"当前数据不支持生成，缺少列: {', '.join(missing)}", 5000)
        sheet.update_preview_status()

    def cancel(self, task_id: str) -> None:
        """状态栏取消。校验可以协作停下；生成要等当前行渲染完，不能强杀。"""
        if task_id == self._validate_task_id:
            self._cancel_validate(task_id)
            return
        if task_id != self._batch_task_id or not self.is_batch_running():
            return
        worker = self._batch_worker
        assert worker is not None
        worker.requestInterruption()
        status_bar = self._sheet.task_status_bar()
        status_bar.update_task(task_id, status_text="正在取消（等待当前行结束）…")
        if self._wait_batch_exit(worker, timeout_ms=600_000):
            return
        if worker.isRunning():
            QMessageBox.warning(
                self._sheet.anchor(),
                "批量生成",
                "当前行仍在渲染，暂时无法停止。请等待本行完成后任务会自动结束。",
            )

    def start(self) -> None:
        """按勾选行批量生成 Word。"""
        sheet = self._sheet
        anchor = sheet.anchor()
        if sheet.rows_still_loading():
            QMessageBox.information(anchor, "批量生成", "整表还在加载，完成后再生成。")
            return
        if self._template_column is None:
            need = "、".join(TEMPLATE_FILE_COLUMNS)
            QMessageBox.information(
                anchor,
                "批量生成",
                f"数据表需包含列「{need}」，填写模板文件名（与数据同级或子路径）或工作区相对路径。",
            )
            return
        rows = sheet.checked_source_rows()
        if not rows:
            QMessageBox.information(anchor, "提示", "请至少勾选一行需要生成的数据。")
            return
        if self.is_batch_running():
            QMessageBox.information(anchor, "请稍候", "任务中心内已有生成任务在运行。")
            return
        workspace = sheet.workspace_root()
        if workspace is None:
            QMessageBox.warning(anchor, "批量生成", "无法解析工作空间根目录。")
            return

        output_parent = sheet.output_parent_id()
        frame = sheet.preview_dataframe().copy()
        conflict = read_file_conflict_strategy()
        if planned_output_collides_existing_file(
            sheet.vfs,
            workspace,
            data_node_id=sheet.node_id,
            df=frame,
            row_indices=rows,
            template_column=self._template_column,
            output_filename_column=self._output_column,
            output_parent_id=output_parent,
        ):
            dialog = BatchDocxConflictStrategyDialog(anchor)
            if dialog.exec() != QDialog.DialogCode.Accepted:
                return
            conflict = dialog.selected_strategy()

        task_id = f"batch-docx-{uuid.uuid4().hex[:10]}"
        title = f"生成{sheet.generation_sheet_label()}文档"
        status_bar = sheet.task_status_bar()
        status_bar.start_task(task_id, title, total=len(rows), current=0, status_text="准备…")
        worker = BatchDocxGenerationWorker(
            workspace,
            sheet.node_id,
            frame,
            rows,
            self._template_column,
            self._output_column,
            output_parent,
            conflict,
            file_name=sheet.file_name,
            sheet_name=sheet.active_sheet_name(),
            file_format=sheet.file_format,
            source_sha256=sheet.source_sha256(),
            parent=anchor,
        )
        self._batch_worker = worker
        self._batch_task_id = task_id
        signals = sheet.preview_signals()

        def on_progress(current: int, total: int, message: str) -> None:
            status_bar.update_task(task_id, current=current, total=total, status_text=message)
            signals.generation_task_progress.emit(task_id, current, total, message)

        worker.progress.connect(on_progress)
        worker.finished_ok.connect(lambda result, tid=task_id: self._on_done(tid, result))
        worker.failed.connect(lambda message, tid=task_id: self._on_failed(tid, message))
        worker.finished.connect(self._clear_batch)
        data_label = f"{Path(sheet.file_name).name} · {sheet.generation_sheet_label()}"
        signals.generation_task_started.emit(task_id, title, data_label, len(rows))
        signals.generation_started.emit(0)
        worker.start()

    def validate(self) -> None:
        """校验勾选行模板里的占位符是否都能对上数据列。"""
        sheet = self._sheet
        anchor = sheet.anchor()
        if sheet.rows_still_loading():
            QMessageBox.information(anchor, "校验模板标记", "整表还在加载，完成后再校验。")
            return
        if self._template_column is None:
            need = "、".join(TEMPLATE_FILE_COLUMNS)
            QMessageBox.information(
                anchor,
                "校验模板标记",
                f"数据表需包含列「{need}」与「{OUTPUT_FILENAME_COLUMN}」。",
            )
            return
        rows = sheet.checked_source_rows()
        if not rows:
            QMessageBox.information(anchor, "提示", "请至少勾选一行需要校验的数据。")
            return
        if self._validate_worker is not None and self._validate_worker.isRunning():
            QMessageBox.information(anchor, "请稍候", "已有模板标记校验任务在运行。")
            return
        if self.is_batch_running():
            QMessageBox.information(anchor, "请稍候", "请等待当前批量生成任务完成后再校验。")
            return
        workspace = sheet.workspace_root()
        if workspace is None:
            QMessageBox.warning(anchor, "校验模板标记", "无法解析工作空间根目录。")
            return

        task_id = f"tpl-validate-{uuid.uuid4().hex[:10]}"
        title = "校验模板标记"
        data_label = f"{Path(sheet.file_name).name} · {sheet.generation_sheet_label()}"
        status_bar = sheet.task_status_bar()
        status_bar.start_task(task_id, title, total=len(rows), current=0, status_text="准备…")
        worker = TemplateMarkerValidationWorker(
            workspace,
            sheet.node_id,
            sheet.preview_dataframe().copy(),
            rows,
            self._template_column,
            data_label,
            anchor,
        )
        self._validate_worker = worker
        self._validate_task_id = task_id
        signals = sheet.preview_signals()

        def on_progress(current: int, total: int, message: str) -> None:
            status_bar.update_task(task_id, current=current, total=total, status_text=message)
            signals.generation_task_progress.emit(task_id, current, total, message)

        worker.progress.connect(on_progress)
        worker.finished_ok.connect(lambda result, tid=task_id: self._on_validate_done(tid, result))
        worker.failed.connect(lambda message, tid=task_id: self._on_validate_failed(tid, message))
        worker.finished.connect(self._clear_validate)
        signals.generation_task_started.emit(task_id, title, data_label, len(rows))
        center = sheet.feature_host().generation_task_center
        record = center.get_record(task_id)
        if record is not None:
            record.task_kind = "template_marker_validate"
        worker.start()

    def shutdown(self) -> None:
        """关闭表格页时等生成和校验线程结束。生成线程不强制杀死。"""
        batch = self._batch_worker
        if batch is not None and batch.isRunning():
            batch.requestInterruption()
            self._wait_batch_exit(batch, timeout_ms=120_000)
        self._disconnect_batch(batch)
        self._clear_batch()
        validate = self._validate_worker
        if validate is not None and validate.isRunning():
            validate.requestInterruption()
            elapsed = 0
            step = 50
            while validate.isRunning() and elapsed < 60_000:
                QApplication.processEvents(QEventLoop.ProcessEventsFlag.AllEvents, step)
                if validate.wait(step):
                    break
                elapsed += step
        self._clear_validate()

    def _on_done(self, task_id: str, result: BatchDocxBatchResult) -> None:
        if task_id != self._batch_task_id:
            return
        sheet = self._sheet
        status_bar = sheet.task_status_bar()
        total_rows = result.success + result.skipped + result.failed
        text = f"成功 {result.success}，跳过 {result.skipped}，失败 {result.failed}"
        if result.cancelled:
            text = f"已取消（部分完成）— {text}"
        status_bar.finish_task(task_id, status_text=text, current=total_rows, total=max(1, total_rows))
        notice = self._refresh_open_results(result.created_node_ids)
        if notice:
            text = f"{text}\n\n{notice}"
            status_bar.show_info(notice, 12_000)
        host = sheet.feature_host()
        if result.created_node_ids:
            host.apply_batch_created_nodes(result.created_node_ids)
        else:
            host.refresh_tree()
        signals = sheet.preview_signals()
        signals.generation_task_finished.emit(task_id, result)
        signals.generation_completed.emit(0)
        anchor = sheet.anchor()
        if result.cancelled:
            QMessageBox.information(anchor, "批量生成", text)
        elif result.errors:
            detail = "\n".join(f"数据行 {index + 1}: {err}" for index, err in result.errors[:12])
            QMessageBox.warning(anchor, "批量生成", f"{text}\n\n{detail}")
        elif result.success == 0 and result.skipped == 0:
            QMessageBox.warning(anchor, "批量生成", "未生成任何文件，请检查模板列与勾选行。")
        else:
            QMessageBox.information(anchor, "批量生成", text)

    def _refresh_open_results(self, node_ids: list[str]) -> str:
        """把刚写入工作区的结果刷到已登记的临时副本。返回外部窗口仍不是新内容时的说明。"""
        sheet = self._sheet
        host = sheet.feature_host()
        vfs = sheet.vfs
        locked: list[str] = []
        pending: list[str] = []
        for node_id in node_ids:
            try:
                data = vfs.read_file_bytes(node_id)
            except Exception:  # noqa: BLE001
                continue
            outcome = host.refresh_external_temp(node_id, data)
            node = vfs.get(node_id)
            name = node.name if node is not None else node_id
            if outcome == "locked":
                locked.append(name)
            elif outcome == "pending":
                pending.append(name)
        return format_external_copy_notice(locked, pending)

    def _on_failed(self, task_id: str, message: str) -> None:
        if task_id != self._batch_task_id:
            return
        status_bar = self._sheet.task_status_bar()
        status_bar.fail_task(task_id, message)
        QMessageBox.critical(self._sheet.anchor(), "批量生成失败", message)
        signals = self._sheet.preview_signals()
        signals.generation_task_failed.emit(task_id, message)
        signals.generation_failed.emit(0, message)

    def _on_validate_done(self, task_id: str, result: object) -> None:
        if task_id != self._validate_task_id:
            return
        if not isinstance(result, TemplateMarkerValidationResult):
            self._on_validate_failed(task_id, "校验结果类型异常")
            return
        status_bar = self._sheet.task_status_bar()
        text = result.summary_text()
        status_bar.finish_task(task_id, status_text=text, current=result.processed, total=max(1, result.total))
        signals = self._sheet.preview_signals()
        signals.generation_task_finished.emit(task_id, result)
        dialog = CopyableTextResultDialog("校验模板标记", text, result.format_report(), self._sheet.anchor())
        dialog.exec()

    def _on_validate_failed(self, task_id: str, message: str) -> None:
        if task_id != self._validate_task_id:
            return
        status_bar = self._sheet.task_status_bar()
        status_bar.fail_task(task_id, message)
        QMessageBox.critical(self._sheet.anchor(), "校验模板标记失败", message)
        signals = self._sheet.preview_signals()
        signals.generation_task_failed.emit(task_id, message)

    def _clear_batch(self) -> None:
        self._batch_worker = None
        self._batch_task_id = None

    def _clear_validate(self) -> None:
        self._validate_worker = None
        self._validate_task_id = None

    def _cancel_validate(self, task_id: str) -> None:
        worker = self._validate_worker
        if worker is None or not worker.isRunning():
            return
        worker.requestInterruption()
        status_bar = self._sheet.task_status_bar()
        status_bar.update_task(task_id, status_text="正在取消…")
        elapsed = 0
        step = 50
        while worker.isRunning() and elapsed < 120_000:
            QApplication.processEvents(QEventLoop.ProcessEventsFlag.AllEvents, step)
            if worker.wait(step):
                return
            elapsed += step

    def _disconnect_batch(self, worker: BatchDocxGenerationWorker | None) -> None:
        if worker is None:
            return
        for signal in (worker.progress, worker.finished_ok, worker.failed, worker.finished):
            try:
                signal.disconnect()
            except (RuntimeError, TypeError):
                pass

    def _wait_batch_exit(self, worker: BatchDocxGenerationWorker, *, timeout_ms: int) -> bool:
        """等当前行渲染完。中途强杀 Word 渲染或数据库写入会把进程打崩。"""
        elapsed = 0
        step = 50
        while worker.isRunning() and elapsed < timeout_ms:
            QApplication.processEvents(QEventLoop.ProcessEventsFlag.AllEvents, step)
            if worker.wait(step):
                return True
            elapsed += step
        return not worker.isRunning()
