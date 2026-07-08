"""虚拟文件节点表格 Tab：只读数据预览 + 列可见性配置 + 批量 Word 生成（CSV / Parquet / JSON / Excel）。"""

from __future__ import annotations

import sys
import uuid
from pathlib import Path
from typing import TYPE_CHECKING

from PySide6.QtCore import QEventLoop, QRect, Qt, QSortFilterProxyModel, QTimer
from PySide6.QtGui import QFontMetrics, QPainter
from PySide6.QtWidgets import (
    QApplication,
    QCheckBox,
    QComboBox,
    QDialog,
    QFrame,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QLineEdit,
    QMenu,
    QMessageBox,
    QPushButton,
    QStackedWidget,
    QStyle,
    QStyleOptionButton,
    QTabWidget,
    QTableView,
    QVBoxLayout,
    QWidget,
)
from loguru import logger

from fx.domain.goal_seek import MatchedGoalSeek, match_presets_to_headers
from fx.domain.template_generation import (
    OUTPUT_FILENAME_COLUMN,
    TEMPLATE_FILE_COLUMNS,
    pick_output_filename_column,
    pick_template_column,
)
from fx.services.batch_docx_generation import (
    BatchDocxBatchResult,
    planned_batch_docx_output_collides_existing_file,
)
from fx.services.excel_goal_seek_service import model_row_indices_to_excel_rows
from fx.services.spreadsheet_service import (
    SpreadsheetService,
    detect_excel_header_layout,
)
from fx.services.virtual_fs import ROOT_NODE_ID, VirtualFsService
from fx.ui.dialogs.batch_docx_conflict_dialog import BatchDocxConflictStrategyDialog
from fx.ui.dialogs.column_config_dialog import ColumnConfigDialog
from fx.ui.models.dataframe_table_model import DataFrameTableModel
from fx.ui.system_open import open_local_default, write_temp_copy
from fx.ui.user_preferences import read_file_conflict_strategy, read_goal_seek_presets
from fx.ui.widgets.busy_indicator import BusyLoadingPanel
from fx.ui.workers.batch_docx_generation_worker import BatchDocxGenerationWorker
from fx.ui.workers.excel_goal_seek_worker import ExcelGoalSeekWorker
from fx.ui.workers.spreadsheet_preview_load_worker import SpreadsheetPreviewLoadWorker

if TYPE_CHECKING:
    from fx.ui.signals import AppSignals

_SPREADSHEET_COLUMN_KEY = "spreadsheet_column_config"
_SPREADSHEET_COLUMN_SHEETS_KEY = "sheets"

_MAX_COLUMNS_FOR_AUTO_RESIZE = 64
# 列数不超过上面常量时，才考虑按内容估列宽（仍受下面单元格上限约束）。
_MAX_CELLS_FOR_COLUMN_AUTOSIZE = 4096
# 列×行上限：对单列短时 ``ResizeToContents`` 仍可能触发布局测量，大表跳过。
_DEFAULT_AUTOFIT_COLUMN_COUNT = 5
_SPREADSHEET_AUTOFIT_COLUMNS_KEY = "autofit_columns"


def _auto_column_width_heuristic_ok(col_count: int, row_count: int) -> bool:
    """是否适合在加载或「自适应所有列」时对整表做按内容列宽（避免主线程长时间阻塞）。"""
    if col_count <= 0 or row_count < 0:
        return False
    if col_count > _MAX_COLUMNS_FOR_AUTO_RESIZE:
        return False
    return col_count * row_count <= _MAX_CELLS_FOR_COLUMN_AUTOSIZE


class _CornerToggleButton(QCheckBox):
    """表头左上角全选/取消勾选。"""

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__("全选", parent)
        self.setTristate(True)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setProperty("compact", True)
        self.setProperty("headerToggle", True)

    def sync_state(self, checked_count: int, row_count: int) -> None:
        if row_count <= 0 or checked_count <= 0:
            self.setCheckState(Qt.CheckState.Unchecked)
            self.setToolTip("点击全选当前数据")
            return
        if checked_count >= row_count:
            self.setCheckState(Qt.CheckState.Checked)
            self.setToolTip("点击取消全选")
            return
        self.setCheckState(Qt.CheckState.PartiallyChecked)
        self.setToolTip("当前为部分选中，点击全选")


class _RowSelectionHeader(QHeaderView):
    """行头勾选（基于源模型行号）。"""

    def __init__(self, model: DataFrameTableModel, parent: QWidget | None = None) -> None:
        super().__init__(Qt.Orientation.Vertical, parent)
        self._model = model
        self.setSectionsClickable(True)
        self.setDefaultAlignment(Qt.AlignmentFlag.AlignCenter)
        self.setMinimumWidth(56)

    def paintSection(self, painter: QPainter, rect: QRect, logical_index: int) -> None:
        super().paintSection(painter, rect, logical_index)

        if logical_index < 0:
            return

        option = QStyleOptionButton()
        option.state = QStyle.StateFlag.State_Enabled
        if self._model.is_row_checked(logical_index):
            option.state |= QStyle.StateFlag.State_On
        else:
            option.state |= QStyle.StateFlag.State_Off

        indicator_rect = self.style().subElementRect(
            QStyle.SubElement.SE_CheckBoxIndicator,
            option,
            self,
        )
        option.rect = QRect(
            rect.left() + 6,
            rect.center().y() - indicator_rect.height() // 2,
            indicator_rect.width(),
            indicator_rect.height(),
        )
        self.style().drawControl(
            QStyle.ControlElement.CE_CheckBox,
            option,
            painter,
            self,
        )

    def mousePressEvent(self, event) -> None:  # noqa: ANN001
        index = self.logicalIndexAt(event.pos())
        if index >= 0:
            self._model.toggle_row_checked(index)
        super().mousePressEvent(event)


class SpreadsheetTab(QWidget):
    """
    从 VFS 读取字节并以**只读**表格展示；支持列可见性配置与按勾选行批量生成 Word。

    Excel 优先 ``pandas`` + ``python-calamine``，失败回退 ``openpyxl``；保留 Excel 隐藏列（批量生成与模板上下文均使用完整列集）。
    不提供单元格编辑与排序。

    同一工作簿多工作表时，从下拉框或树切换表会由主窗口**整页替换为新 Tab**（相同 ``fx_tab_key``），
    避免在同一 ``QTableView`` 上残留上一表的列宽与表头状态。
    """

    def __init__(
        self,
        node_id: str,
        vfs: VirtualFsService,
        host: QWidget,
        parent: QWidget | None = None,
        *,
        initial_sheet_name: str | None = None,
        preferred_sheet: str | None = None,
    ) -> None:
        super().__init__(parent)
        self._node_id = node_id
        self._vfs = vfs
        self._host = host
        self._signals: AppSignals | None = getattr(host, "signals", None)
        self._ss = SpreadsheetService()
        self._initial_sheet_name = initial_sheet_name.strip() if initial_sheet_name else None
        self._preferred_sheet = preferred_sheet.strip() if preferred_sheet else None

        node = vfs.get(node_id)
        self._file_name = node.name if node is not None else node_id
        self._raw: bytes = b""
        self._file_format = ""
        self._visible_columns: set[str] = set()
        self._autofit_columns: set[str] = set()
        self._template_column: str | None = None
        self._output_column: str | None = None
        self._batch_worker: BatchDocxGenerationWorker | None = None
        self._active_batch_task_id: str | None = None
        self._sheet_load_seq: int = 0
        self._sheet_worker: SpreadsheetPreviewLoadWorker | None = None
        # 表头先 ResizeToContents 再延迟切 Interactive 时，用于丢弃过期 QTimer 回调。
        self._header_interactive_switch_seq: int = 0
        self._prepare_spreadsheet_destroy_done: bool = False
        # 最近一次成功加载的工作表名；批量生成进行中阻止切换表时用于恢复下拉框。
        self._fx_last_committed_sheet: str | None = None
        self._goal_seek_worker: ExcelGoalSeekWorker | None = None
        self._goal_seek_task_id: str | None = None
        self._goal_seek_matches: list[MatchedGoalSeek] = []
        self._goal_seek_buttons: dict[str, QPushButton] = {}

        self._setup_ui()
        if self._signals is not None:
            self._signals.cancel_generation_task.connect(
                self._on_cancel_generation_requested,
                Qt.ConnectionType.UniqueConnection,
            )
        QTimer.singleShot(0, self._load_file)

    def _setup_ui(self) -> None:
        root = QVBoxLayout(self)
        root.setContentsMargins(4, 4, 4, 4)
        root.setSpacing(0)

        self._stack = QStackedWidget(self)
        self._busy = BusyLoadingPanel(
            self._stack,
            title="正在加载表格",
            subtitle="正在读取文件并解析数据，请稍候。",
            show_bar=True,
        )
        self._stack.addWidget(self._busy)

        self._content = QWidget(self._stack)
        content_layout = QVBoxLayout(self._content)
        content_layout.setContentsMargins(4, 4, 4, 4)
        content_layout.setSpacing(4)

        top = QHBoxLayout()
        self._sheet_label = QLabel("工作表:")
        top.addWidget(self._sheet_label)
        self._sheet_combo = QComboBox()
        self._sheet_combo.setMinimumWidth(150)
        self._sheet_combo.currentTextChanged.connect(self._on_sheet_changed)
        top.addWidget(self._sheet_combo)
        top.addSpacing(16)

        self._search = QLineEdit()
        self._search.setPlaceholderText("筛选显示…")
        self._search.setClearButtonEnabled(True)
        self._search.setMaximumWidth(280)
        self._search.textChanged.connect(self._on_search)
        top.addWidget(self._search)
        top.addStretch()

        self._goal_seek_actions = QWidget(self._content)
        self._goal_seek_actions_layout = QHBoxLayout(self._goal_seek_actions)
        self._goal_seek_actions_layout.setContentsMargins(0, 0, 0, 0)
        self._goal_seek_actions_layout.setSpacing(6)
        self._goal_seek_actions.setVisible(False)
        top.addWidget(self._goal_seek_actions)

        self._excel_open_btn = QPushButton("Excel打开")
        self._excel_open_btn.setToolTip(
            "将工作区中的工作簿导出为临时副本，使用系统默认程序（如 Microsoft Excel）打开；"
            "保存后可将更改同步回工作区（与从树「系统打开」行为一致）。",
        )
        self._excel_open_btn.clicked.connect(self._on_excel_open_clicked)
        self._excel_open_btn.setVisible(False)
        top.addWidget(self._excel_open_btn)

        self._config_btn = QPushButton("列配置")
        self._config_btn.setToolTip("配置表格中显示的列（只读预览下不可编辑单元格）")
        self._config_btn.clicked.connect(self._show_column_config)
        top.addWidget(self._config_btn)

        self._gen_btn = QPushButton("生成文档")
        self._gen_btn.setVisible(False)
        self._gen_btn.clicked.connect(self._on_batch_generate)
        top.addWidget(self._gen_btn)

        content_layout.addLayout(top)

        self._model = DataFrameTableModel(read_only=True)
        self._proxy = QSortFilterProxyModel()
        self._proxy.setSourceModel(self._model)
        self._proxy.setFilterCaseSensitivity(Qt.CaseSensitivity.CaseInsensitive)
        self._proxy.setFilterKeyColumn(-1)

        self._table = QTableView()
        self._table.setModel(self._proxy)
        self._table.setAlternatingRowColors(True)
        self._table.setSortingEnabled(False)
        self._table.setEditTriggers(QTableView.EditTrigger.NoEditTriggers)
        self._table.horizontalHeader().setSortIndicatorShown(False)
        self._table.horizontalHeader().setDefaultSectionSize(120)
        self._table.horizontalHeader().setStretchLastSection(False)
        self._table.verticalHeader().setDefaultSectionSize(28)
        self._table.setVerticalHeader(_RowSelectionHeader(self._model, self._table))
        self._table.setSelectionBehavior(QTableView.SelectionBehavior.SelectItems)
        self._table.horizontalHeader().setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
        self._table.horizontalHeader().customContextMenuRequested.connect(self._header_context_menu)

        self._model.modelReset.connect(self._refresh_batch_generate_ui)
        self._model.headerDataChanged.connect(lambda *_: self._on_header_state_changed())

        self._setup_corner_toggle_button()
        frame = QFrame(self._content)
        frame.setObjectName("spreadsheetPreviewFrame")
        frame.setStyleSheet(
            "#spreadsheetPreviewFrame { border: 1px solid #E0E0E0; border-radius: 4px; }",
        )
        fl = QVBoxLayout(frame)
        fl.setContentsMargins(0, 0, 0, 0)
        fl.addWidget(self._table)
        content_layout.addWidget(frame, 1)

        self._status = QLabel()
        self._status.setProperty("secondary", True)
        content_layout.addWidget(self._status)

        self._stack.addWidget(self._content)
        root.addWidget(self._stack)
        self._stack.setCurrentWidget(self._busy)

    @property
    def node_id(self) -> str:
        return self._node_id

    @property
    def is_dirty(self) -> bool:
        """只读预览不产生保存脏状态。"""
        return False

    def _emit_status(self, message: str, timeout_ms: int = 3000) -> None:
        if self._signals is not None:
            self._signals.status_message.emit(message, timeout_ms)

    def refresh_validity_row_highlight(self) -> None:
        """全局「有效期行底色」设置保存后，由主窗口调用以刷新当前表着色。"""
        self._model.refresh_validity_row_backgrounds()

    def refresh_goal_seek_ui(self) -> None:
        """全局变量求解规则保存后，由主窗口调用以刷新工具栏求解按钮。"""
        sheet = self._sheet_combo.currentText() or self.property("fx_sheet_name")
        if sheet and self._file_format in {".xlsx", ".xlsm"}:
            self._refresh_goal_seek_buttons(str(sheet))

    def _load_file(self) -> None:
        try:
            self._raw = self._vfs.read_file_bytes(self._node_id)
        except Exception as e:  # noqa: BLE001
            QMessageBox.warning(self, "打开失败", f"无法读取文件:\n{e}")
            self._stack.setCurrentWidget(self._content)
            self._update_excel_open_button_visibility()
            return

        self._file_format = self._ss.detect_format_from_name(self._file_name)
        if not self._file_format:
            QMessageBox.warning(self, "打开失败", f"不支持的扩展名: {self._file_name}")
            self._stack.setCurrentWidget(self._content)
            self._update_excel_open_button_visibility()
            return

        sheets = self._ss.get_sheet_names_from_bytes(self._raw, name=self._file_name)
        self._sheet_combo.blockSignals(True)
        self._sheet_combo.clear()
        self._sheet_combo.addItems(sheets)
        self._sheet_combo.blockSignals(False)

        is_workbook = self._file_format in {".xlsx", ".xlsm"}
        if is_workbook:
            self.setProperty("fx_workbook_node_id", self._node_id)

        hide_sheet_switcher = is_workbook and self._initial_sheet_name is not None
        show_sheet_switcher = is_workbook and len(sheets) > 1 and not hide_sheet_switcher
        self._sheet_combo.setVisible(show_sheet_switcher)
        self._sheet_label.setVisible(show_sheet_switcher)

        pick = 0
        if self._preferred_sheet:
            found = self._sheet_combo.findText(self._preferred_sheet)
            if found >= 0:
                pick = found
        elif is_workbook and self._initial_sheet_name:
            found = self._sheet_combo.findText(self._initial_sheet_name)
            if found >= 0:
                pick = found

        if sheets:
            self._sheet_combo.blockSignals(True)
            self._sheet_combo.setCurrentIndex(pick)
            self._sheet_combo.blockSignals(False)
            self._load_sheet(self._sheet_combo.currentText())
        else:
            self._stack.setCurrentWidget(self._content)
        self._update_excel_open_button_visibility()

    def _update_excel_open_button_visibility(self) -> None:
        """仅 Excel 工作簿（.xlsx / .xlsm）显示「Excel打开」。"""
        is_excel = self._file_format in {".xlsx", ".xlsm"}
        self._excel_open_btn.setVisible(is_excel)
        if not is_excel:
            self._clear_goal_seek_buttons()

    @staticmethod
    def _goal_seek_button_label(matched: MatchedGoalSeek) -> str:
        label = matched.preset.label.strip()
        if label:
            return f"{label}(变量)求解"
        return "(变量)求解"

    def _clear_goal_seek_buttons(self) -> None:
        self._goal_seek_matches = []
        self._goal_seek_buttons.clear()
        while self._goal_seek_actions_layout.count():
            item = self._goal_seek_actions_layout.takeAt(0)
            w = item.widget()
            if w is not None:
                w.deleteLater()
        self._goal_seek_actions.setVisible(False)

    def _refresh_goal_seek_buttons(self, sheet_name: str) -> None:
        """根据当前预览表头列名与全局正则规则显示/隐藏求解按钮。"""
        self._clear_goal_seek_buttons()
        if self._file_format not in {".xlsx", ".xlsm"} or not self._raw:
            return
        if sys.platform != "win32":
            return
        presets = read_goal_seek_presets()
        if not presets:
            return
        try:
            headers = [str(c) for c in self._model.dataframe.columns if str(c).strip()]
            matches = match_presets_to_headers(headers, presets)
        except Exception as e:  # noqa: BLE001
            logger.warning("[goal_seek] 表头匹配失败: {}", e)
            return
        if not matches:
            return
        self._goal_seek_matches = matches
        busy = self._goal_seek_worker is not None and self._goal_seek_worker.isRunning()
        for matched in matches:
            btn = QPushButton(self._goal_seek_button_label(matched))
            tip = (
                f"公式列：{matched.goal_header}\n"
                f"变量列：{matched.var_header}\n"
                f"目标值：{matched.preset.goal_value}\n"
                "仅对左侧行头已勾选的数据行执行求解。"
            )
            btn.setToolTip(tip)
            btn.setEnabled(not busy)
            pid = matched.preset.id
            btn.clicked.connect(lambda _checked=False, m=matched: self._on_goal_seek_clicked(m))
            self._goal_seek_buttons[pid] = btn
            self._goal_seek_actions_layout.addWidget(btn)
        self._goal_seek_actions.setVisible(True)

    def _set_goal_seek_buttons_enabled(self, enabled: bool) -> None:
        for btn in self._goal_seek_buttons.values():
            btn.setEnabled(enabled)

    def _on_goal_seek_clicked(self, matched: MatchedGoalSeek) -> None:
        if self._file_format not in {".xlsx", ".xlsm"}:
            return
        if sys.platform != "win32":
            QMessageBox.information(
                self,
                "变量求解",
                "Excel 单变量求解需要 Windows 与本机 Microsoft Excel。",
            )
            return
        if self._goal_seek_worker is not None and self._goal_seek_worker.isRunning():
            QMessageBox.information(self, "请稍候", "已有变量求解任务正在进行。")
            return
        checked = self._model.checked_rows()
        if not checked:
            QMessageBox.information(self, "变量求解", "请至少勾选一行需要求解的数据。")
            return
        sheet_name = str(self.property("fx_sheet_name") or self._sheet_combo.currentText())
        if not sheet_name:
            return
        try:
            data = self._raw if self._raw else self._vfs.read_file_bytes(self._node_id)
        except Exception as e:  # noqa: BLE001
            QMessageBox.warning(self, "变量求解", f"无法读取工作簿：\n{e}")
            return
        excel_rows = model_row_indices_to_excel_rows(
            checked,
            first_data_row_1based=detect_excel_header_layout(data, sheet_name).first_data_row_1based,
        )

        task_id = f"goal-seek-{uuid.uuid4().hex[:10]}"
        title = self._goal_seek_button_label(matched)
        sb = getattr(self._host, "status_bar", None)
        if sb is not None:
            sb.start_task(
                task_id,
                title,
                total=0,
                current=0,
                status_text="正在启动 Excel…",
            )
        self._goal_seek_task_id = task_id
        self._set_goal_seek_buttons_enabled(False)

        worker = ExcelGoalSeekWorker(
            data,
            file_name=self._file_name,
            sheet_name=sheet_name,
            matched=matched,
            excel_rows=excel_rows,
            parent=self,
        )
        self._goal_seek_worker = worker

        def on_progress(cur: int, total: int, msg: str) -> None:
            if sb is not None:
                if total > 0:
                    sb.update_task(
                        task_id,
                        current=cur,
                        total=total,
                        status_text=msg,
                    )
                else:
                    sb.update_task(task_id, status_text=msg)

        def on_failed(msg: str) -> None:
            self._goal_seek_worker = None
            self._goal_seek_task_id = None
            self._set_goal_seek_buttons_enabled(True)
            if sb is not None:
                sb.fail_task(task_id, msg)
            QMessageBox.warning(self, "变量求解失败", msg)

        def on_finished_ok(new_bytes: bytes, ok: int, fail: int) -> None:
            self._goal_seek_worker = None
            self._goal_seek_task_id = None
            try:
                self._vfs.write_file_bytes(self._node_id, new_bytes)
                self._raw = new_bytes
                self._load_sheet(sheet_name)
                summary = f"完成：成功 {ok} 行"
                if fail:
                    summary += f"，失败 {fail} 行"
                if sb is not None:
                    sb.finish_task(task_id, status_text=summary)
                self._emit_status(summary, 4000)
                detail = summary
                if fail:
                    detail += "。\n请查看状态栏任务详情。"
                else:
                    detail += "。"
                QMessageBox.information(self, title, detail)
            except Exception as e:  # noqa: BLE001
                if sb is not None:
                    sb.fail_task(task_id, str(e))
                QMessageBox.warning(self, "写入失败", str(e))
            finally:
                self._set_goal_seek_buttons_enabled(True)

        worker.progress.connect(on_progress)
        worker.failed.connect(on_failed)
        worker.finished_ok.connect(on_finished_ok)
        worker.finished.connect(lambda: setattr(self, "_goal_seek_worker", None))
        worker.start()

    def _on_excel_open_clicked(self) -> None:
        """导出临时副本并用系统默认程序打开，便于在 Excel 中编辑完整工作簿。"""
        if self._file_format not in {".xlsx", ".xlsm"}:
            return
        tmp: Path | None = None
        try:
            data = self._raw if self._raw else self._vfs.read_file_bytes(self._node_id)
            tmp = write_temp_copy(self._file_name, data, prefix="fx_xlsx_open_")
            open_local_default(tmp)
            reg = getattr(self.window(), "register_external_temp_open", None)
            if callable(reg):
                reg(self._node_id, tmp)
            self._emit_status(f"已使用系统默认程序打开: {self._file_name}", 2500)
        except Exception as e:  # noqa: BLE001
            if tmp is not None:
                try:
                    tmp.unlink(missing_ok=True)
                except OSError:
                    pass
            QMessageBox.warning(self, "打开失败", str(e))

    def is_workbook_sheet_pinned(self) -> bool:
        """树中虚拟 sheet 行打开：隐藏工作表下拉框，只能从树切换表。"""
        return self._initial_sheet_name is not None

    def focus_sheet(self, sheet_name: str) -> bool:
        idx = self._sheet_combo.findText(sheet_name)
        if idx < 0:
            return False
        if (
            self._sheet_combo.currentIndex() == idx
            and self.property("fx_sheet_name") == sheet_name
            and self._model.rowCount() > 0
        ):
            return True
        repl = getattr(self._host, "replace_spreadsheet_preview_sheet", None)
        if callable(repl):
            repl(self, sheet_name)
            return True
        self._sheet_combo.blockSignals(True)
        self._sheet_combo.setCurrentIndex(idx)
        self._sheet_combo.blockSignals(False)
        self._load_sheet(sheet_name)
        return True

    def _on_sheet_changed(self, sheet_name: str) -> None:
        if not sheet_name:
            return
        repl = getattr(self._host, "replace_spreadsheet_preview_sheet", None)
        if callable(repl):
            repl(self, sheet_name)
            return
        self._load_sheet(sheet_name)

    def _load_sheet(self, sheet_name: str) -> None:
        self._stack.setCurrentWidget(self._busy)
        QTimer.singleShot(0, lambda sn=sheet_name: self._start_sheet_load_worker(sn))

    def _start_sheet_load_worker(self, sheet_name: str) -> None:
        running = self._sheet_worker
        if (
            running is not None
            and running.isRunning()
            and running.sheet_name == sheet_name
        ):
            return
        self._sheet_load_seq += 1
        seq = self._sheet_load_seq
        w = SpreadsheetPreviewLoadWorker(
            self._raw,
            file_name=self._file_name,
            sheet_name=sheet_name,
            file_format=self._file_format,
            parent=self,
        )
        self._sheet_worker = w
        w.finished_ok.connect(lambda df, s=seq, sn=sheet_name: self._on_sheet_load_ok(df, s, sn))
        w.failed.connect(lambda err, s=seq: self._on_sheet_load_failed(err, s))
        w.finished.connect(self._on_sheet_worker_finished)
        w.start()

    def _on_sheet_load_ok(self, df: object, seq: int, sheet_name: str) -> None:
        if seq != self._sheet_load_seq:
            return
        try:
            self._model.set_dataframe(df)
            self._load_column_config_from_extra()
            self._emit_status(f"已加载: {self._file_name} / {sheet_name}")
            if self._file_format in {".xlsx", ".xlsm"}:
                self.setProperty("fx_sheet_name", sheet_name)
                self._fx_last_committed_sheet = sheet_name
                self._sync_workbook_tab_caption(sheet_name)
            self._refresh_batch_generate_ui()
            if self._file_format in {".xlsx", ".xlsm"}:
                self._refresh_goal_seek_buttons(sheet_name)
            else:
                self._clear_goal_seek_buttons()
            self._schedule_table_view_refresh()
        except Exception as e:  # noqa: BLE001
            QMessageBox.warning(self, "加载失败", f"无法加载数据:\n{e}")
        finally:
            self._stack.setCurrentWidget(self._content)

    def _on_sheet_load_failed(self, err: str, seq: int) -> None:
        if seq != self._sheet_load_seq:
            return
        QMessageBox.warning(self, "加载失败", f"无法加载数据:\n{err}")
        self._stack.setCurrentWidget(self._content)

    def _on_sheet_worker_finished(self) -> None:
        self._sheet_worker = None

    def _schedule_table_view_refresh(self) -> None:
        self._proxy.invalidate()
        self._table.clearSelection()
        QTimer.singleShot(0, self._refresh_table_view_after_load)

    def _schedule_horizontal_header_switch_to_interactive(self) -> None:
        """下一事件循环把表头切回可拖拽；与短时 ``ResizeToContents`` 初始化配合（避免长期占用该模式）。"""
        self._header_interactive_switch_seq += 1
        seq = self._header_interactive_switch_seq
        QTimer.singleShot(0, lambda s=seq: self._switch_horizontal_header_to_interactive(s))

    def _switch_horizontal_header_to_interactive(self, seq: int) -> None:
        if seq != self._header_interactive_switch_seq:
            return
        self._table.horizontalHeader().setSectionResizeMode(QHeaderView.ResizeMode.Interactive)

    def _default_autofit_column_names(self, columns: list[str], visible: list[str] | None = None) -> list[str]:
        """无保存配置时：默认前若干列（在可见列范围内）按内容自适应。"""
        vis = [str(c) for c in (visible if visible is not None else columns)]
        return vis[:_DEFAULT_AUTOFIT_COLUMN_COUNT]

    def _apply_horizontal_header_resize_policy(self) -> None:
        """
        仅对「列宽自适应」勾选的列短时 ``ResizeToContents``，再切回 ``Interactive``（可拖拽）。

        不对整表统一自适应，避免大表加载卡顿；未勾选列保持可手动拖拽列宽。
        """
        hdr = self._table.horizontalHeader()
        hdr.setStretchLastSection(False)
        all_columns = [str(c) for c in self._model.dataframe.columns]
        n_row = self._proxy.rowCount()
        if not all_columns:
            hdr.setSectionResizeMode(QHeaderView.ResizeMode.Interactive)
            return

        any_autofit = False
        for index, col_name in enumerate(all_columns):
            if self._table.isColumnHidden(index):
                hdr.setSectionResizeMode(index, QHeaderView.ResizeMode.Interactive)
                continue
            if col_name in self._autofit_columns and _auto_column_width_heuristic_ok(1, n_row):
                hdr.setSectionResizeMode(index, QHeaderView.ResizeMode.ResizeToContents)
                any_autofit = True
            else:
                hdr.setSectionResizeMode(index, QHeaderView.ResizeMode.Interactive)

        if any_autofit:
            self._schedule_horizontal_header_switch_to_interactive()

    def _refresh_table_view_after_load(self) -> None:
        self._header_interactive_switch_seq += 1
        self._table.setUpdatesEnabled(False)
        try:
            self._table.doItemsLayout()
            self._table.horizontalHeader().viewport().update()
            self._table.verticalHeader().viewport().update()
            self._apply_horizontal_header_resize_policy()
            self._table.updateGeometry()
            self._table.viewport().update()
            self._update_corner_toggle_geometry()
        finally:
            self._table.setUpdatesEnabled(True)

    def reload_from_vfs(self) -> None:
        try:
            self._raw = self._vfs.read_file_bytes(self._node_id)
        except Exception as e:  # noqa: BLE001
            QMessageBox.warning(self, "刷新失败", f"无法读取工作区文件:\n{e}")
            return
        sheet = self._sheet_combo.currentText()
        if sheet:
            self._load_sheet(sheet)
        self._emit_status("已从外部更新数据预览", 3500)

    def _sync_workbook_tab_caption(self, sheet_name: str) -> None:
        if self._file_format not in {".xlsx", ".xlsm"}:
            return
        tw: QWidget | None = self.parentWidget()
        while tw is not None and not isinstance(tw, QTabWidget):
            tw = tw.parentWidget()
        if tw is None:
            return
        idx = tw.indexOf(self)
        if idx < 0:
            return
        base = Path(self._file_name).name
        single_sheet_from_tree = self._initial_sheet_name is not None
        if single_sheet_from_tree or self._sheet_combo.count() > 1:
            tw.setTabText(idx, f"{base} — {sheet_name}")
        else:
            tw.setTabText(idx, base)

    def _load_column_config_from_extra(self) -> None:
        node = self._vfs.get(self._node_id)
        if node is None:
            return
        raw_cfg = node.extra.get(_SPREADSHEET_COLUMN_KEY)
        cols = [str(c) for c in self._model.dataframe.columns]
        cfg = self._column_config_for_current_sheet(raw_cfg, cols)
        if cfg is None:
            visible = cols
            autofit = self._default_autofit_column_names(cols, visible)
            self._apply_column_config(visible, autofit)
            return
        v = cfg.get("visible_columns")
        visible = [str(x) for x in v] if isinstance(v, list) else cols
        raw_af = cfg.get(_SPREADSHEET_AUTOFIT_COLUMNS_KEY)
        if isinstance(raw_af, list):
            col_set = set(cols)
            autofit = [str(x) for x in raw_af if str(x) in col_set and str(x) in visible]
        else:
            autofit = self._default_autofit_column_names(cols, visible)
        self._apply_column_config(visible, autofit)

    def _column_config_for_current_sheet(self, raw_cfg: object, cols: list[str]) -> dict | None:
        if not isinstance(raw_cfg, dict):
            return None
        if self._file_format in {".xlsx", ".xlsm"}:
            sheets = raw_cfg.get(_SPREADSHEET_COLUMN_SHEETS_KEY)
            sheet = self._sheet_combo.currentText().strip()
            if isinstance(sheets, dict) and sheet:
                cfg = sheets.get(sheet)
                if isinstance(cfg, dict):
                    return cfg
            if self._column_config_intersects(raw_cfg, cols):
                return raw_cfg
            return None
        return raw_cfg

    def _column_config_intersects(self, cfg: dict, cols: list[str]) -> bool:
        col_set = set(cols)
        values = cfg.get("visible_columns")
        if isinstance(values, list) and any(str(v) in col_set for v in values):
            return True
        values = cfg.get("editable_columns")
        if isinstance(values, list) and any(str(v) in col_set for v in values):
            return True
        values = cfg.get(_SPREADSHEET_AUTOFIT_COLUMNS_KEY)
        return isinstance(values, list) and any(str(v) in col_set for v in values)

    def _save_column_config_patch(self, visible_columns: list[str], autofit_columns: list[str]) -> None:
        vis_set = set(visible_columns)
        af = [str(c) for c in autofit_columns if str(c) in vis_set]
        cfg = {
            "visible_columns": list(visible_columns),
            _SPREADSHEET_AUTOFIT_COLUMNS_KEY: af,
        }
        if self._file_format in {".xlsx", ".xlsm"}:
            node = self._vfs.get(self._node_id)
            raw = node.extra.get(_SPREADSHEET_COLUMN_KEY) if node is not None else None
            root_cfg = dict(raw) if isinstance(raw, dict) else {}
            sheets = root_cfg.get(_SPREADSHEET_COLUMN_SHEETS_KEY)
            if not isinstance(sheets, dict):
                sheets = {}
            sheet = self._sheet_combo.currentText().strip()
            if sheet:
                sheets[sheet] = cfg
            root_cfg[_SPREADSHEET_COLUMN_SHEETS_KEY] = sheets
            payload = {_SPREADSHEET_COLUMN_KEY: root_cfg}
        else:
            payload = {_SPREADSHEET_COLUMN_KEY: cfg}
        self._vfs.merge_node_extra(self._node_id, payload)

    def save(self) -> None:
        """兼容主窗口：数据为只读预览，不落盘。"""
        self._emit_status("当前为只读数据预览，无需保存表格", 2500)

    def _on_search(self, text: str) -> None:
        self._proxy.setFilterFixedString(text)
        self._update_status()

    def _setup_corner_toggle_button(self) -> None:
        self._table.setCornerButtonEnabled(False)
        self._corner_toggle = _CornerToggleButton(self._table)
        self._corner_toggle.clicked.connect(self._toggle_all_rows)

        self._table.horizontalHeader().geometriesChanged.connect(self._update_corner_toggle_geometry)
        self._table.verticalHeader().geometriesChanged.connect(self._update_corner_toggle_geometry)
        QTimer.singleShot(0, self._update_corner_toggle_geometry)

    def _update_corner_toggle_geometry(self) -> None:
        frame = self._table.frameWidth()
        header_height = self._table.horizontalHeader().height()
        header_width = max(self._table.verticalHeader().width(), 72)
        self._corner_toggle.setGeometry(
            frame + 2,
            frame,
            max(header_width - 4, 56),
            header_height,
        )
        self._corner_toggle.raise_()
        self._corner_toggle.sync_state(self._model.checked_count(), self._model.rowCount())

    def _header_context_menu(self, pos) -> None:  # noqa: ANN001
        col = self._table.horizontalHeader().logicalIndexAt(pos)
        if col < 0:
            return
        menu = QMenu(self)
        act_auto_fit = menu.addAction("自适应列宽")
        act_auto_fit_all = menu.addAction("自适应所有列宽")
        action = menu.exec(self._table.horizontalHeader().mapToGlobal(pos))
        if action == act_auto_fit:
            self._table.resizeColumnToContents(col)
        elif action == act_auto_fit_all:
            ncols = self._model.columnCount()
            nrows = self._proxy.rowCount()
            cells = ncols * nrows
            if ncols > _MAX_COLUMNS_FOR_AUTO_RESIZE:
                self._emit_status(
                    f"当前共 {ncols} 列，超过全表自适应列数上限（{_MAX_COLUMNS_FOR_AUTO_RESIZE}），"
                    "请使用「自适应列宽」逐列操作，以免界面长时间无响应。",
                    7000,
                )
            elif cells > _MAX_CELLS_FOR_COLUMN_AUTOSIZE:
                self._emit_status(
                    f"当前约 {nrows} 行 × {ncols} 列（约 {cells} 格），超过全表自适应安全上限 "
                    f"（{_MAX_CELLS_FOR_COLUMN_AUTOSIZE} 格），批量测量会长时间阻塞界面。"
                    "请逐列「自适应列宽」或先缩小筛选范围。",
                    9000,
                )
            else:
                hdr = self._table.horizontalHeader()
                hdr.setSectionResizeMode(QHeaderView.ResizeMode.ResizeToContents)
                self._schedule_horizontal_header_switch_to_interactive()

    def _show_column_config(self) -> None:
        if self._model.dataframe.empty:
            return
        columns = list(self._model.dataframe.columns)
        visible = self._current_dialog_visible_columns(columns)
        autofit = self._current_dialog_autofit_columns(columns, visible)

        dialog = ColumnConfigDialog(
            columns,
            list(visible),
            None,
            self,
            visible_only=True,
            enable_autofit=True,
            autofit_columns=autofit,
        )
        if dialog.exec():
            vis = dialog.visible_columns
            af = dialog.autofit_columns
            self._save_column_config_patch(vis, af)
            self._apply_column_config(vis, af)
            self._emit_status("列配置已保存", 2000)

    def _workspace_root_from_host(self) -> Path | None:
        binding = getattr(self._host, "_binding", None)
        if binding is None:
            return None
        root = getattr(binding, "workspace_root", None)
        return Path(root).resolve() if root is not None else None

    def _clear_batch_worker(self) -> None:
        self._batch_worker = None
        self._active_batch_task_id = None

    def _disconnect_batch_worker(self, worker: BatchDocxGenerationWorker | None) -> None:
        if worker is None:
            return
        for sig in (worker.progress, worker.finished_ok, worker.failed, worker.finished):
            try:
                sig.disconnect()
            except (RuntimeError, TypeError):
                pass

    def _wait_batch_worker_exit(self, worker: BatchDocxGenerationWorker, *, timeout_ms: int) -> bool:
        """
        协作式等待批量生成线程结束，并泵送 Qt 事件以便 ``finished_ok`` 在主线程执行。

        不使用 ``QThread.terminate()``：渲染 Word / SQLAlchemy 中途强杀会导致进程崩溃。
        """
        elapsed = 0
        step = 50
        while worker.isRunning() and elapsed < timeout_ms:
            QApplication.processEvents(QEventLoop.ProcessEventsFlag.AllEvents, step)
            if worker.wait(step):
                return True
            elapsed += step
        return not worker.isRunning()

    def _on_cancel_generation_requested(self, task_id: str) -> None:
        if task_id != self._active_batch_task_id:
            return
        w = self._batch_worker
        if w is None or not w.isRunning():
            return
        w.requestInterruption()
        sb = getattr(self._host, "status_bar", None)
        if sb is not None:
            sb.update_task(task_id, status_text="正在取消（等待当前行结束）…")
        if self._wait_batch_worker_exit(w, timeout_ms=600_000):
            return
        if w.isRunning():
            QMessageBox.warning(
                self,
                "批量生成",
                "当前行仍在渲染，暂时无法停止。请等待本行完成后任务会自动结束。",
            )

    def _on_batch_done(self, task_id: str, result: BatchDocxBatchResult) -> None:
        if task_id != self._active_batch_task_id:
            return
        sb = getattr(self._host, "status_bar", None)
        total_rows = result.success + result.skipped + result.failed
        text = f"成功 {result.success}，跳过 {result.skipped}，失败 {result.failed}"
        if result.cancelled:
            text = f"已取消（部分完成）— {text}"
        if sb is not None:
            sb.finish_task(task_id, status_text=text, current=total_rows, total=max(1, total_rows))
        apply_nodes = getattr(self._host, "apply_batch_created_nodes", None)
        if callable(apply_nodes) and result.created_node_ids:
            apply_nodes(result.created_node_ids)
        else:
            resync = getattr(self._host, "resync_tree_folders_under_parents_of_nodes", None)
            if callable(resync) and result.created_node_ids:
                resync(result.created_node_ids)
            else:
                refresh = getattr(self._host, "refresh_tree", None)
                if callable(refresh):
                    refresh()
        sig = self._signals
        if sig is not None:
            sig.generation_task_finished.emit(task_id, result)
            sig.generation_completed.emit(0)
        if result.cancelled:
            QMessageBox.information(self, "批量生成", text)
        elif result.errors:
            detail = "\n".join(f"数据行 {i + 1}: {err}" for i, err in result.errors[:12])
            # more = "\n…" if len(result.errors) > 12 else ""
            QMessageBox.warning(self, "批量生成", f"{text}\n\n{detail}")
        elif result.success == 0 and result.skipped == 0:
            QMessageBox.warning(self, "批量生成", "未生成任何文件，请检查模板列与勾选行。")
        else:
            QMessageBox.information(self, "批量生成", text)

    def _on_batch_failed(self, task_id: str, message: str) -> None:
        if task_id != self._active_batch_task_id:
            return
        sb = getattr(self._host, "status_bar", None)
        if sb is not None:
            sb.fail_task(task_id, message)
        QMessageBox.critical(self, "批量生成失败", message)
        sig = self._signals
        if sig is not None:
            sig.generation_task_failed.emit(task_id, message)
            sig.generation_failed.emit(0, message)

    def _on_batch_generate(self) -> None:
        if self._template_column is None:
            need_tpl = "、".join(TEMPLATE_FILE_COLUMNS)
            QMessageBox.information(
                self,
                "批量生成",
                f"数据表需包含列「{need_tpl}」，填写模板文件名（与数据同级或子路径）或工作区相对路径。",
            )
            return
        rows = self._model.checked_rows()
        if not rows:
            QMessageBox.information(self, "提示", "请至少勾选一行需要生成的数据。")
            return
        if self._batch_worker is not None and self._batch_worker.isRunning():
            QMessageBox.information(self, "请稍候", "任务中心内已有生成任务在运行。")
            return

        wr = self._workspace_root_from_host()
        if wr is None:
            QMessageBox.warning(self, "批量生成", "无法解析工作空间根目录。")
            return

        out_parent = self._default_output_parent_id()
        df = self._model.dataframe.copy()

        conflict = read_file_conflict_strategy()
        if planned_batch_docx_output_collides_existing_file(
            self._vfs,
            wr,
            data_node_id=self._node_id,
            df=df,
            row_indices=rows,
            template_column=self._template_column,
            output_filename_column=self._output_column,
            output_parent_id=out_parent,
        ):
            dlg = BatchDocxConflictStrategyDialog(self)
            if dlg.exec() != QDialog.DialogCode.Accepted:
                return
            conflict = dlg.selected_strategy()

        task_id = f"batch-docx-{uuid.uuid4().hex[:10]}"
        gen_task_title = f"生成{self._current_sheet_name_for_generation_ui()}文档"
        sb = getattr(self._host, "status_bar", None)
        if sb is not None:
            sb.start_task(
                task_id,
                gen_task_title,
                total=len(rows),
                current=0,
                status_text="准备…",
            )

        worker = BatchDocxGenerationWorker(
            wr,
            self._node_id,
            df,
            rows,
            self._template_column,
            self._output_column,
            out_parent,
            conflict,
            self,
        )
        self._batch_worker = worker
        self._active_batch_task_id = task_id

        def on_progress(cur: int, tot: int, msg: str) -> None:
            if sb is not None:
                sb.update_task(task_id, current=cur, total=tot, status_text=msg)
            if self._signals is not None:
                self._signals.generation_task_progress.emit(task_id, cur, tot, msg)

        worker.progress.connect(on_progress)
        worker.finished_ok.connect(lambda res, tid=task_id: self._on_batch_done(tid, res))
        worker.failed.connect(lambda msg, tid=task_id: self._on_batch_failed(tid, msg))
        worker.finished.connect(self._clear_batch_worker)
        sig = self._signals
        if sig is not None:
            data_label = f"{Path(self._file_name).name} · {self._current_sheet_name_for_generation_ui()}"
            sig.generation_task_started.emit(task_id, gen_task_title, data_label, len(rows))
            sig.generation_started.emit(0)
        worker.start()

    def _current_sheet_name_for_generation_ui(self) -> str:
        name = self._sheet_combo.currentText().strip()
        if name:
            return name
        return Path(self._file_name).stem

    def _default_output_parent_id(self) -> str:
        node = self._vfs.get(self._node_id)
        if node is None:
            return ROOT_NODE_ID
        return node.parent_id if node.parent_id is not None else ROOT_NODE_ID

    def _build_generate_button_text(self) -> str:
        full = f"生成{self._current_sheet_name_for_generation_ui()}文档"
        metrics = QFontMetrics(self.font())
        return metrics.elidedText(full, Qt.TextElideMode.ElideRight, 180)

    def _refresh_batch_generate_ui(self) -> None:
        df = self._model.dataframe
        if df.empty:
            self._gen_btn.setVisible(False)
            self._update_status()
            return
        cols = [str(c) for c in df.columns]
        self._template_column = pick_template_column(cols)
        self._output_column = pick_output_filename_column(cols)
        has_tpl = self._template_column is not None
        has_save = any(str(c).strip() == OUTPUT_FILENAME_COLUMN for c in cols)
        can = has_tpl and has_save
        self._gen_btn.setVisible(can)
        stem_doc = f"生成{self._current_sheet_name_for_generation_ui()}文档"
        if can:
            self._gen_btn.setText(self._build_generate_button_text())
            tc = "、".join(TEMPLATE_FILE_COLUMNS)
            self._gen_btn.setToolTip(
                f"{stem_doc}\n\n"
                f"需含「{tc}」与「{OUTPUT_FILENAME_COLUMN}」列；"
                f"生成结果默认落在数据文件所在目录。"
            )
        else:
            if not df.empty:
                missing: list[str] = []
                if not has_tpl:
                    missing.append("/".join(TEMPLATE_FILE_COLUMNS))
                if not has_save:
                    missing.append(OUTPUT_FILENAME_COLUMN)
                self._emit_status(f"当前数据不支持生成，缺少列: {', '.join(missing)}", 5000)
        self._update_status()

    def _update_status(self) -> None:
        df = self._model.dataframe
        filtered = ""
        if self._proxy.rowCount() != self._model.rowCount():
            filtered = f"  |  筛选显示: {self._proxy.rowCount()} 行"
        visible = ""
        if self._visible_columns:
            visible = f"  |  显示列: {len(self._visible_columns)}"
        checked = f"  |  已勾选: {self._model.checked_count()} / {self._model.rowCount()}"
        self._status.setText(
            f"{len(df)} 行 × {len(df.columns)} 列（只读）{filtered}{visible}{checked}",
        )

    def _toggle_all_rows(self) -> None:
        should_check_all = self._model.checked_count() != self._model.rowCount()
        self._model.set_all_checked(should_check_all)
        self._update_corner_toggle_geometry()
        self._emit_status("已全选当前数据" if should_check_all else "已取消全选", 2000)
        self._update_status()

    def _on_header_state_changed(self) -> None:
        self._update_corner_toggle_geometry()
        self._update_status()

    def _apply_column_config(
        self,
        visible_columns: list[str],
        autofit_columns: list[str] | None = None,
    ) -> None:
        all_columns = [str(c) for c in self._model.dataframe.columns]
        all_set = set(all_columns)
        visible_set = {str(c) for c in visible_columns if str(c) in all_set}
        if not visible_set and all_columns:
            visible_set = set(all_columns)
        self._visible_columns = visible_set
        if autofit_columns is not None:
            self._autofit_columns = {
                str(c) for c in autofit_columns if str(c) in visible_set
            }
        elif not self._autofit_columns:
            self._autofit_columns = set(self._default_autofit_column_names(all_columns, list(visible_set)))
        hidden_columns: list[str] = []
        self._table.setUpdatesEnabled(False)
        try:
            for index, column_name in enumerate(all_columns):
                user_hidden = column_name not in visible_set
                if user_hidden:
                    hidden_columns.append(column_name)
                self._table.setColumnHidden(index, user_hidden)
        finally:
            self._table.setUpdatesEnabled(True)
        logger.debug("hidden: {}->{}/{}", hidden_columns, len(hidden_columns), len(all_columns))
        self._refresh_batch_generate_ui()
        self._apply_horizontal_header_resize_policy()

    def _current_dialog_visible_columns(self, columns: list[str]) -> list[str]:
        if not self._visible_columns:
            return [str(c) for c in columns]
        return [str(c) for c in columns if str(c) in self._visible_columns]

    def _current_dialog_autofit_columns(self, columns: list[str], visible: list[str]) -> list[str]:
        if self._autofit_columns:
            return [str(c) for c in columns if str(c) in self._autofit_columns]
        return self._default_autofit_column_names(columns, visible)

    def prepare_destroy(self) -> None:
        """在 ``removeTab``/``deleteLater`` 前释放加载线程（``closeEvent`` 在 deleteLater 路径可能不调）。"""
        if self._prepare_spreadsheet_destroy_done:
            return
        self._prepare_spreadsheet_destroy_done = True
        self._sheet_load_seq += 1
        w = self._sheet_worker
        if w is not None and w.isRunning():
            w.wait(120_000)
        bw = self._batch_worker
        if bw is not None and bw.isRunning():
            bw.requestInterruption()
            self._wait_batch_worker_exit(bw, timeout_ms=120_000)
        self._disconnect_batch_worker(bw)
        self._clear_batch_worker()
        gw = self._goal_seek_worker
        if gw is not None and gw.isRunning():
            gw.requestInterruption()
            gw.wait(30_000)
        self._goal_seek_worker = None

    def closeEvent(self, event) -> None:  # type: ignore[override]
        """取消挂起的表格加载任务后再销毁。"""
        self.prepare_destroy()
        super().closeEvent(event)


__all__ = ["SpreadsheetTab"]
