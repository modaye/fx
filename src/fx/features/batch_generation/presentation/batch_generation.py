"""表格页上的批量生成（Word / Excel 分开）以及生成前的模板标记校验。

生成按钮来自全局规则：一条规则在当前表头里只命中唯一一列时，
这一列里的 Word 行和 Excel 行各出现一个按钮。工具栏最多直接显示 3 个，
其余放在「更多生成」菜单里。两个入口仍共用同一套渲染与落盘逻辑。
"""

from __future__ import annotations

import uuid
from dataclasses import dataclass
from pathlib import Path
from typing import Protocol

from PySide6.QtCore import QEventLoop, Qt
from PySide6.QtGui import QFontMetrics
from PySide6.QtWidgets import (
    QApplication,
    QDialog,
    QHBoxLayout,
    QMenu,
    QMessageBox,
    QPushButton,
    QWidget,
)

from fx.domain.generation_rules import (
    TOOLBAR_GENERATION_BUTTON_LIMIT,
    RuleMatchOutcome,
    diagnose_generation_rules,
    generation_button_label,
    match_generation_rules,
)
from fx.domain.template_generation import OUTPUT_FILENAME_COLUMN
from fx.features.batch_generation.application.api import (
    BatchDocxBatchResult,
    planned_output_collides_existing_file,
    rows_for_template_format,
)
from fx.services.external_edit import format_external_copy_notice
from fx.services.template_engine.base import TemplateFormat
from fx.services.template_marker_validation import TemplateMarkerValidationResult
from fx.core.vfs.service import VirtualFsService
from fx.ui.components.status_bar import AppStatusBar
from fx.ui.dialogs.batch_docx_conflict_dialog import BatchDocxConflictStrategyDialog
from fx.ui.dialogs.copyable_text_result_dialog import CopyableTextResultDialog
from fx.ui.host_shell import HostShell
from fx.ui.signals import AppSignals
from fx.ui.user_preferences import (
    read_document_generation_rules,
    read_file_conflict_strategy,
)
from fx.features.batch_generation.presentation.generation_worker import BatchDocxGenerationWorker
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


@dataclass(frozen=True, slots=True)
class GenerationTarget:
    """工具栏上的一个生成入口：某一列里的一种模板格式。"""

    rule_label: str
    column: str
    template_format: TemplateFormat
    rows: tuple[int, ...]
    """整表中使用该列、该格式模板的行（0-based）。"""
    filename_column: str = OUTPUT_FILENAME_COLUMN
    """生成结果的保存文件名取自哪一列；由规则锁定，不再依赖固定表头。"""

    def title(self, sheet_label: str) -> str:
        """按钮、菜单和任务标题共用的文案。"""
        return generation_button_label(
            self.rule_label,
            sheet_label,
            self.template_format.display_name,
        )

    @property
    def action_label(self) -> str:
        """对话框标题。规则没写显示名时退回格式名。"""
        name = self.rule_label.strip() or self.template_format.display_name
        return f"生成 {name} 文档"


class SpreadsheetBatchGenerationController:
    """按生成规则重建工具栏按钮，并持有生成线程与校验线程。"""

    def __init__(
        self,
        sheet: BatchGenerationSheet,
        actions: QWidget,
        layout: QHBoxLayout,
        more_button: QPushButton,
        validate_button: QPushButton,
    ) -> None:
        self._sheet = sheet
        self._actions = actions
        self._layout = layout
        self._more_button = more_button
        self._validate_button = validate_button
        self._template_columns: tuple[str, ...] = ()
        self._filename_columns: tuple[str, ...] = ()
        self._targets: tuple[GenerationTarget, ...] = ()
        self._batch_worker: BatchDocxGenerationWorker | None = None
        self._batch_task_id: str | None = None
        self._batch_title: str = "批量生成"
        self._validate_worker: TemplateMarkerValidationWorker | None = None
        self._validate_task_id: str | None = None
        validate_button.clicked.connect(self.validate)

    def targets_for(self, template_format: TemplateFormat) -> tuple[GenerationTarget, ...]:
        """当前表里某一种格式的全部生成入口，含收进菜单的那些。"""
        return tuple(item for item in self._targets if item.template_format is template_format)

    def is_batch_running(self) -> bool:
        worker = self._batch_worker
        return worker is not None and worker.isRunning()

    def refresh_actions(self) -> None:
        """按当前列名和全局规则重建生成按钮。正在加载整表时按钮保持禁用。"""
        self._clear_generation_buttons()
        sheet = self._sheet
        frame = sheet.preview_dataframe()
        if frame.empty:
            self._template_columns = ()
            self._filename_columns = ()
            self._targets = ()
            self._validate_button.setVisible(False)
            sheet.update_preview_status()
            return

        columns = sheet.preview_column_names()
        rules = read_document_generation_rules()
        matches = match_generation_rules(columns, rules)
        outcomes = diagnose_generation_rules(columns, rules)
        self._template_columns = tuple(item.column for item in matches)
        self._filename_columns = tuple(item.filename_column for item in matches)
        if not matches:
            self._targets = ()
            self._validate_button.setVisible(False)
            self._report_unusable_rules(outcomes)
            sheet.update_preview_status()
            return

        targets: list[GenerationTarget] = []
        all_rows = list(range(len(frame)))
        for item in matches:
            for template_format in (TemplateFormat.WORD, TemplateFormat.EXCEL):
                rows = rows_for_template_format(frame, all_rows, item.column, template_format)
                if not rows:
                    continue
                targets.append(
                    GenerationTarget(
                        rule_label=item.rule.label,
                        column=item.column,
                        template_format=template_format,
                        rows=tuple(rows),
                        filename_column=item.filename_column,
                    ),
                )
        self._targets = tuple(targets)
        enabled = not sheet.rows_still_loading()
        metrics = QFontMetrics(sheet.font())
        sheet_label = sheet.generation_sheet_label()
        direct = targets[:TOOLBAR_GENERATION_BUTTON_LIMIT]
        overflow = targets[TOOLBAR_GENERATION_BUTTON_LIMIT:]
        for target in direct:
            button = QPushButton(self._actions)
            self._style_generation_button(button, target, sheet_label, metrics, enabled)
            button.clicked.connect(lambda _checked=False, current=target: self.start(current))
            self._layout.addWidget(button)
        self._actions.setVisible(bool(direct))
        if direct:
            self._actions.adjustSize()
        self._fill_overflow_menu(overflow, sheet_label, enabled)
        self._validate_button.setVisible(True)
        self._validate_button.setEnabled(enabled)
        column_names = "、".join(self._template_columns)
        filename_names = "、".join(dict.fromkeys(self._filename_columns))
        self._validate_button.setToolTip(
            "校验勾选行模板中的占位符是否都能对上数据表列名（Word 与 Excel 模板均可）。"
            f"当前对上的模板列：{column_names}；保存文件名列：{filename_names}。"
            "结果写入任务中心。"
        )
        sheet.update_preview_status()

    def _style_generation_button(
        self,
        button: QPushButton,
        target: GenerationTarget,
        sheet_label: str,
        metrics: QFontMetrics,
        enabled: bool,
    ) -> None:
        """给直接显示的按钮写上文案、提示和可用状态。"""
        label = target.title(sheet_label)
        button.setText(metrics.elidedText(label, Qt.TextElideMode.ElideRight, 200))
        button.setEnabled(enabled)
        button.setToolTip(self._target_tooltip(target, label))

    def _target_tooltip(self, target: GenerationTarget, label: str) -> str:
        """按钮和菜单项悬停时说明对应的列与格式。"""
        return (
            f"{label}\n\n"
            f"模板列：「{target.column}」；保存文件名列：「{target.filename_column}」。"
            f"只处理该列以 {target.template_format.suffix} 结尾的勾选行；"
            "生成结果默认落在数据文件所在目录。"
        )

    def _fill_overflow_menu(
        self,
        overflow: list[GenerationTarget],
        sheet_label: str,
        enabled: bool,
    ) -> None:
        """第 4 个及之后的入口放进「更多生成」。"""
        old_menu = self._more_button.menu()
        self._more_button.setMenu(None)
        if old_menu is not None:
            old_menu.deleteLater()
        if not overflow:
            self._more_button.setVisible(False)
            return
        menu = QMenu(self._more_button)
        for target in overflow:
            label = target.title(sheet_label)
            action = menu.addAction(label)
            action.setEnabled(enabled)
            action.setToolTip(self._target_tooltip(target, label))
            action.triggered.connect(lambda _checked=False, current=target: self.start(current))
        self._more_button.setMenu(menu)
        self._more_button.setEnabled(enabled)
        self._more_button.setVisible(True)

    def _clear_generation_buttons(self) -> None:
        """去掉上一轮规则生成的按钮，并收起溢出菜单。"""
        while self._layout.count():
            item = self._layout.takeAt(0)
            widget = item.widget()
            if widget is not None:
                widget.deleteLater()
        self._actions.setVisible(False)
        old_menu = self._more_button.menu()
        self._more_button.setMenu(None)
        if old_menu is not None:
            old_menu.deleteLater()
        self._more_button.setVisible(False)

    def _report_unusable_rules(self, outcomes: list[RuleMatchOutcome]) -> None:
        """
        规则对不上时，在状态栏说明具体是哪一段没命中。

        空表不重复提示。多条规则都不可用时只列前两条，避免状态栏被刷满。
        """
        if self._sheet.preview_dataframe().empty:  # type: ignore[union-attr]
            return
        reasons = [reason for reason in (item.unusable_reason() for item in outcomes) if reason]
        if not reasons:
            return
        listed = "；".join(reasons[:2])
        if len(reasons) > 2:
            listed += f"；等 {len(reasons)} 条规则"
        self._sheet.emit_status(
            f"当前数据不支持生成：{listed}。请在「生成文档规则」中调整表头正则。",
            8000,
        )

    # ---------------------------------------------------------------- 取消

    def _request_batch_cancel(self) -> None:
        """向生成线程发出协作取消。关窗和切库只请求，不等待整批结束。"""
        worker = self._batch_worker
        if worker is not None and worker.isRunning():
            worker.request_task_cancel()

    def cancel(self, task_id: str) -> None:
        """状态栏取消。校验可以协作停下；生成要等当前行渲染完，不能强杀。"""
        if task_id == self._validate_task_id:
            self._cancel_validate(task_id)
            return
        if task_id != self._batch_task_id or not self.is_batch_running():
            return
        worker = self._batch_worker
        assert worker is not None
        worker.request_task_cancel()
        status_bar = self._sheet.task_status_bar()
        status_bar.update_task(task_id, status_text="正在取消（等待当前行结束）…")
        if self._wait_batch_exit(worker, timeout_ms=600_000):
            return
        if worker.isRunning():
            QMessageBox.warning(
                self._sheet.anchor(),
                self._batch_title,
                "当前行仍在渲染，暂时无法停止。请等待本行完成后任务会自动结束。",
            )

    # ---------------------------------------------------------------- 生成

    def start(self, target: GenerationTarget) -> None:
        """按勾选行，用 ``target`` 指定的模板列和格式批量生成文档。"""
        sheet = self._sheet
        anchor = sheet.anchor()
        title_name = target.action_label
        if sheet.rows_still_loading():
            QMessageBox.information(anchor, title_name, "整表还在加载，完成后再生成。")
            return
        if target.column not in self._template_columns:
            QMessageBox.information(
                anchor,
                title_name,
                f"数据表需包含列「{target.column}」与保存文件名列「{target.filename_column}」，"
                "模板单元格填写模板文件名（与数据同级或子路径）或工作区相对路径。",
            )
            return

        checked = sheet.checked_source_rows()
        if not checked:
            QMessageBox.information(anchor, "提示", "请至少勾选一行需要生成的数据。")
            return

        frame = sheet.preview_dataframe()
        rows = rows_for_template_format(frame, checked, target.column, target.template_format)
        if not rows:
            QMessageBox.information(
                anchor,
                title_name,
                f"勾选行中没有使用 {target.template_format.display_name} 模板（"
                f"{target.template_format.suffix}）的数据；"
                f"当前表共有 {len(target.rows)} 行使用该格式模板。",
            )
            return

        if self.is_batch_running():
            QMessageBox.information(anchor, "请稍候", "任务中心内已有生成任务在运行。")
            return
        workspace = sheet.workspace_root()
        if workspace is None:
            QMessageBox.warning(anchor, title_name, "无法解析工作空间根目录。")
            return

        output_parent = sheet.output_parent_id()
        data = frame.copy()
        conflict = read_file_conflict_strategy()
        if planned_output_collides_existing_file(
            sheet.vfs,
            workspace,
            data_node_id=sheet.node_id,
            df=data,
            row_indices=rows,
            template_column=target.column,
            output_filename_column=target.filename_column,
            output_parent_id=output_parent,
        ):
            dialog = BatchDocxConflictStrategyDialog(anchor)
            if dialog.exec() != QDialog.DialogCode.Accepted:
                return
            conflict = dialog.selected_strategy()

        task_id = f"batch-docx-{uuid.uuid4().hex[:10]}"
        title = target.title(sheet.generation_sheet_label())
        self._batch_title = title
        status_bar = sheet.task_status_bar()
        status_bar.start_task(task_id, title, total=len(rows), current=0, status_text="准备…")
        catalog = sheet.feature_host().workspace_catalog()
        worker = BatchDocxGenerationWorker(
            workspace,
            sheet.node_id,
            data,
            rows,
            target.column,
            target.filename_column,
            output_parent,
            conflict,
            template_format=target.template_format,
            file_name=sheet.file_name,
            sheet_name=sheet.active_sheet_name(),
            file_format=sheet.file_format,
            source_sha256=sheet.source_sha256(),
            vfs_open=None if catalog is None else catalog.worker_open_kwargs(),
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
        board = getattr(sheet.feature_host(), "background_tasks", None)
        if board is not None:
            board.register(task_id, lambda _task_id: self._request_batch_cancel())
            board.track(
                task_id,
                name=title,
                cancellable=True,
                workspace_bound=True,
                running=self.is_batch_running,
                worker=worker,
            )
        worker.start()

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
        title = self._batch_title
        if result.cancelled:
            QMessageBox.information(anchor, title, text)
        elif result.errors:
            detail = "\n".join(f"数据行 {index + 1}: {err}" for index, err in result.errors[:12])
            QMessageBox.warning(anchor, title, f"{text}\n\n{detail}")
        elif result.success == 0 and result.skipped == 0:
            QMessageBox.warning(anchor, title, "未生成任何文件，请检查模板列与勾选行。")
        else:
            QMessageBox.information(anchor, title, text)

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
        QMessageBox.critical(self._sheet.anchor(), f"{self._batch_title}失败", message)
        signals = self._sheet.preview_signals()
        signals.generation_task_failed.emit(task_id, message)
        signals.generation_failed.emit(0, message)

    # ---------------------------------------------------------------- 校验模板标记

    def validate(self) -> None:
        """校验勾选行模板里的占位符是否都能对上数据列（Word 与 Excel 均适用）。"""
        sheet = self._sheet
        anchor = sheet.anchor()
        if sheet.rows_still_loading():
            QMessageBox.information(anchor, "校验模板标记", "整表还在加载，完成后再校验。")
            return
        if not self._template_columns:
            QMessageBox.information(
                anchor,
                "校验模板标记",
                "数据表需有规则唯一对上的模板列与保存文件名列。"
                "可在「生成文档规则」中调整两段表头正则。",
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
            list(self._template_columns),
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
        board = getattr(self._sheet.feature_host(), "background_tasks", None)
        if board is not None:
            board.register(task_id, lambda _task_id: self._cancel_validate(task_id))
            board.track(
                task_id,
                name=title,
                cancellable=True,
                workspace_bound=True,
                running=lambda: self._validate_worker is not None and self._validate_worker.isRunning(),
                worker=worker,
            )
        worker.start()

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

    # ---------------------------------------------------------------- 生命周期

    def shutdown(self) -> None:
        """关闭表格页时等生成和校验线程结束。生成线程不强制杀死。"""
        batch = self._batch_worker
        if batch is not None and batch.isRunning():
            batch.request_task_cancel()
            self._wait_batch_exit(batch, timeout_ms=120_000)
        if batch is not None and batch.isRunning():
            self._disconnect_batch(batch)
            batch.setParent(None)
            batch.finished.connect(batch.deleteLater)
            self._batch_worker = None
        else:
            self._disconnect_batch(batch)
            self._clear_batch()
        validate = self._validate_worker
        if validate is not None and validate.isRunning():
            validate.request_task_cancel()
            elapsed = 0
            step = 50
            while validate.isRunning() and elapsed < 60_000:
                QApplication.processEvents(QEventLoop.ProcessEventsFlag.AllEvents, step)
                if validate.wait(step):
                    break
                elapsed += step
        if validate is not None and validate.isRunning():
            for signal in (validate.progress, validate.finished_ok, validate.failed):
                try:
                    signal.disconnect()
                except (RuntimeError, TypeError):
                    pass
            validate.setParent(None)
            validate.finished.connect(validate.deleteLater)
            self._validate_worker = None
        else:
            self._clear_validate()

    def _clear_batch(self) -> None:
        task_id = self._batch_task_id
        board = getattr(self._sheet.feature_host(), "background_tasks", None)
        if board is not None and task_id is not None:
            board.unregister(task_id)
        self._batch_worker = None
        self._batch_task_id = None

    def _clear_validate(self) -> None:
        task_id = self._validate_task_id
        board = getattr(self._sheet.feature_host(), "background_tasks", None)
        if board is not None and task_id is not None:
            board.unregister(task_id)
        self._validate_worker = None
        self._validate_task_id = None

    def _cancel_validate(self, task_id: str) -> None:
        worker = self._validate_worker
        if worker is None or not worker.isRunning():
            return
        worker.request_task_cancel()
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
