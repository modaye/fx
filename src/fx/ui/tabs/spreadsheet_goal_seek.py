"""表格页上的变量求解：匹配表头、启动 Excel、把结果写回工作区。"""

from __future__ import annotations

import sys
import uuid
from pathlib import Path
from typing import Protocol

from PySide6.QtWidgets import QHBoxLayout, QMessageBox, QPushButton, QWidget

from fx.domain.goal_seek import MatchedGoalSeek, match_presets_to_headers
from fx.core.document.excel.header import detect_excel_header_layout
from fx.core.document.excel.goal_seek import model_row_indices_to_excel_rows
from fx.core.document.excel.metadata import is_workbook_extension
from fx.core.events.workspace_types import (
    Origin,
    origin,
)
from fx.core.vfs.service import VirtualFsService
from fx.ui.components.status_bar import AppStatusBar
from fx.presentation.ports.host import HostShell
from fx.ui.user_preferences import read_goal_seek_presets
from fx.presentation.adapters.qt_task_worker import request_worker_cancel
from fx.ui.workers.excel_goal_seek_worker import ExcelGoalSeekWorker

__all__ = ["SpreadsheetGoalSeekController", "goal_seek_button_label"]


class GoalSeekSheet(Protocol):
    """求解编排从表格页读取的内容，以及写回后如何重载。"""

    @property
    def node_id(self) -> str:
        """工作区节点 id。"""

    @property
    def file_name(self) -> str:
        """工作簿文件名。"""

    @property
    def file_format(self) -> str:
        """小写扩展名，例如 ``.xlsx``。"""

    @property
    def raw_bytes(self) -> bytes:
        """当前预览使用的工作簿字节。"""

    @property
    def vfs(self) -> VirtualFsService:
        """写入求解结果的工作区。"""

    def anchor(self) -> QWidget:
        """对话框父控件。"""

    def feature_host(self) -> HostShell:
        """提供临时副本登记与状态栏的主窗口。"""

    def task_status_bar(self) -> AppStatusBar:
        """状态栏，用于显示求解进度。"""

    def preview_headers(self) -> list[str]:
        """当前表的列名，用来匹配求解规则。"""

    def checked_source_rows(self) -> list[int]:
        """用户勾选的源模型行号。"""

    def active_sheet_name(self) -> str:
        """正在预览的工作表名。"""

    def replace_raw_and_reload(self, data: bytes, sheet_name: str) -> None:
        """用新字节替换预览并重新加载这一张表。"""

    def emit_status(self, message: str, timeout_ms: int) -> None:
        """状态栏短消息。"""


def goal_seek_button_label(matched: MatchedGoalSeek) -> str:
    """工具栏按钮文案。规则有名称时带上名称。"""
    return preset_button_label(matched.preset.label)


def preset_button_label(label: str) -> str:
    """由规则显示名得到工具栏按钮文案。"""
    text = label.strip()
    if text:
        return f"{text}(变量)求解"
    return "(变量)求解"


class SpreadsheetGoalSeekController:
    """根据当前表头显示求解按钮，并持有正在运行的求解线程。"""

    def __init__(self, sheet: GoalSeekSheet, actions: QWidget, layout: QHBoxLayout) -> None:
        self._sheet = sheet
        self._actions = actions
        self._layout = layout
        self._worker: ExcelGoalSeekWorker | None = None
        self._task_id: str | None = None
        self._buttons: dict[str, QPushButton] = {}
        self._alive = True

    def is_running(self) -> bool:
        worker = self._worker
        return worker is not None and worker.isRunning()

    def clear(self) -> None:
        """去掉全部求解按钮。非 Excel 或没有匹配规则时调用。"""
        self._buttons.clear()
        while self._layout.count():
            item = self._layout.takeAt(0)
            widget = item.widget()
            if widget is not None:
                widget.deleteLater()
        self._actions.setVisible(False)

    def refresh(self, _sheet_name: str) -> None:
        """按当前列名和全局规则重建按钮。正在求解时按钮保持禁用。

        只有公式列和变量列都唯一对上表头的规则才会出现按钮。
        """
        self.clear()
        sheet = self._sheet
        if not is_workbook_extension(sheet.file_format) or not sheet.raw_bytes:
            return
        if sys.platform != "win32":
            return
        presets = read_goal_seek_presets()
        if not presets:
            return
        try:
            headers = sheet.preview_headers()
        except Exception as exc:  # noqa: BLE001
            from loguru import logger

            logger.warning("[goal_seek] 读取表头失败: {}", exc)
            return
        matched = match_presets_to_headers(headers, presets)
        if not matched:
            return
        busy = self.is_running()
        for item in matched:
            button = QPushButton(goal_seek_button_label(item), self._actions)
            button.setToolTip(
                f"公式列：{item.goal_header}\n"
                f"变量列：{item.var_header}\n"
                f"目标值：{item.preset.goal_value}\n"
                "仅对左侧行头已勾选的数据行执行求解。"
            )
            button.setEnabled(not busy)
            button.clicked.connect(lambda _checked=False, current=item: self.start(current))
            self._buttons[item.preset.id] = button
            self._layout.addWidget(button)
        self._actions.setVisible(True)
        self._actions.adjustSize()

    def refresh_current(self) -> None:
        """设置对话框保存规则后，按当前工作表重画按钮。"""
        sheet = self._sheet
        if not is_workbook_extension(sheet.file_format):
            return
        name = sheet.active_sheet_name()
        if name:
            self.refresh(name)

    def start(self, matched: MatchedGoalSeek) -> None:
        """对勾选行执行一次单变量求解。"""
        sheet = self._sheet
        anchor = sheet.anchor()
        if not is_workbook_extension(sheet.file_format):
            return
        if sys.platform != "win32":
            QMessageBox.information(anchor, "变量求解", "Excel 单变量求解需要 Windows 与本机 Microsoft Excel。")
            return
        if self.is_running():
            QMessageBox.information(anchor, "请稍候", "已有变量求解任务正在进行。")
            return
        checked = sheet.checked_source_rows()
        if not checked:
            QMessageBox.information(anchor, "变量求解", "请至少勾选一行需要求解的数据。")
            return
        sheet_name = sheet.active_sheet_name()
        if not sheet_name:
            return
        try:
            data = sheet.raw_bytes if sheet.raw_bytes else sheet.vfs.read_file_bytes(sheet.node_id)
        except Exception as exc:  # noqa: BLE001
            QMessageBox.warning(anchor, "变量求解", f"无法读取工作簿：\n{exc}")
            return
        excel_rows = model_row_indices_to_excel_rows(
            checked,
            first_data_row_1based=detect_excel_header_layout(data, sheet_name).first_data_row_1based,
        )
        external_path = self._external_workbook_path()
        task_id = f"goal-seek-{uuid.uuid4().hex[:10]}"
        title = goal_seek_button_label(matched)
        status_bar = sheet.task_status_bar()
        status_bar.start_task(task_id, title, total=0, current=0, status_text="正在启动 Excel…")
        self._set_buttons_enabled(False)
        worker = ExcelGoalSeekWorker(
            data,
            file_name=sheet.file_name,
            sheet_name=sheet_name,
            matched=matched,
            excel_rows=excel_rows,
            workbook_path=external_path,
            parent=anchor,
        )
        self._worker = worker

        def on_progress(current: int, total: int, message: str) -> None:
            if total > 0:
                status_bar.update_task(task_id, current=current, total=total, status_text=message)
            else:
                status_bar.update_task(task_id, status_text=message)

        def on_failed(message: str) -> None:
            self._worker = None
            if not self._alive:
                return
            self._set_buttons_enabled(True)
            status_bar.fail_task(task_id, message)
            QMessageBox.warning(anchor, "变量求解失败", message)

        def on_finished_ok(new_bytes: bytes, ok: int, fail: int) -> None:
            cancelled = worker.is_cancel_requested()
            self._worker = None
            if cancelled or not self._alive:
                if cancelled and self._alive:
                    self._set_buttons_enabled(True)
                    status_bar.fail_task(task_id, "已取消")
                return
            try:
                with origin(Origin.GOAL_SEEK):
                    sheet.vfs.write_file_bytes(sheet.node_id, new_bytes)
                host = sheet.feature_host()
                if external_path is None:
                    host.push_bytes_to_external_temp(sheet.node_id, new_bytes)
                else:
                    host.touch_external_temp_registration(sheet.node_id, external_path)
                sheet.replace_raw_and_reload(new_bytes, sheet_name)
                summary = f"完成：成功 {ok} 行"
                if fail:
                    summary += f"，未收敛或失败 {fail} 行"
                status_bar.finish_task(task_id, status_text=summary)
                sheet.emit_status(summary, 4000)
                if ok == 0:
                    QMessageBox.warning(
                        anchor,
                        title,
                        f"{summary}。\n"
                        "未改写任何变量单元格。请确认目标列是公式、变量列可改，"
                        "且勾选行在数据区内。",
                    )
                elif fail:
                    QMessageBox.warning(
                        anchor,
                        title,
                        f"{summary}。\n部分行 Goal Seek 未收敛，请检查公式与初值。",
                    )
                else:
                    QMessageBox.information(anchor, title, f"{summary}。")
            except Exception as exc:  # noqa: BLE001
                status_bar.fail_task(task_id, str(exc))
                QMessageBox.warning(anchor, "写入失败", str(exc))
            finally:
                self._set_buttons_enabled(True)

        worker.progress.connect(on_progress)
        worker.failed.connect(on_failed)
        worker.finished_ok.connect(on_finished_ok)
        worker.finished.connect(self._forget_worker)
        self._task_id = task_id
        board = getattr(sheet.feature_host(), "background_tasks", None)
        if board is not None:
            board.register(task_id, lambda _task_id, current=worker: request_worker_cancel(current))
            board.track(
                task_id,
                name=title,
                cancellable=True,
                workspace_bound=True,
                running=self.is_running,
                worker=worker,
            )
        worker.start()

    def shutdown(self) -> None:
        """关闭表格页时停掉尚未结束的求解。"""
        self._alive = False
        worker = self._worker
        self._worker = None
        if worker is None:
            return
        for signal in (worker.progress, worker.failed, worker.finished_ok):
            try:
                signal.disconnect()
            except (RuntimeError, TypeError):
                pass
        if worker.isRunning():
            request_worker_cancel(worker)
            if not worker.wait(5000):
                worker.setParent(None)
                worker.finished.connect(worker.deleteLater)
                return
        worker.deleteLater()

    def _forget_worker(self) -> None:
        task_id = self._task_id
        board = getattr(self._sheet.feature_host(), "background_tasks", None)
        if board is not None and task_id is not None:
            board.unregister(task_id)
        self._task_id = None
        self._worker = None

    def _set_buttons_enabled(self, enabled: bool) -> None:
        for button in self._buttons.values():
            button.setEnabled(enabled)

    def _external_workbook_path(self) -> Path | None:
        """工作簿已用系统 Excel 打开时，直接在那份临时文件上求解。"""
        found = self._sheet.feature_host().find_external_temp_path_for_node(self._sheet.node_id)
        if isinstance(found, Path) and found.is_file():
            return found
        return None
