"""虚拟文件节点对应的表格编辑 Tab（CSV / Parquet / JSON / Excel）。"""

from __future__ import annotations

import uuid
from pathlib import Path
from typing import TYPE_CHECKING

import pandas as pd
from PySide6.QtCore import QRect, Qt, QSortFilterProxyModel, QTimer
from PySide6.QtGui import QFontMetrics, QPainter
from PySide6.QtWidgets import (
    QComboBox,
    QDialog,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QLineEdit,
    QMenu,
    QMessageBox,
    QPushButton,
    QStyle,
    QStyleOptionButton,
    QTableView,
    QTabWidget,
    QVBoxLayout,
    QWidget,
    QCheckBox,
)
from loguru import logger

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
from fx.services.excel_workbook_editor import (
    apply_sheet_patch_edits_to_workbook_bytes,
    load_sheet_display_and_formula_state,
)
from fx.services.spreadsheet_service import SpreadsheetService, excel_hidden_column_0based_indexes_bytes
from fx.services.virtual_fs import ROOT_NODE_ID, VirtualFsService
from fx.ui.dialogs.batch_docx_conflict_dialog import BatchDocxConflictStrategyDialog
from fx.ui.dialogs.column_config_dialog import ColumnConfigDialog
from fx.ui.models.dataframe_table_model import DataFrameTableModel
from fx.ui.user_preferences import read_file_conflict_strategy
from fx.ui.workers.batch_docx_generation_worker import BatchDocxGenerationWorker
from fx.ui.workers.excel_recalc_worker import ExcelRecalcWorker

if TYPE_CHECKING:
    from fx.ui.signals import AppSignals

_SPREADSHEET_COLUMN_KEY = "spreadsheet_column_config"
_SPREADSHEET_COLUMN_SHEETS_KEY = "sheets"

# ``resizeColumnsToContents`` 会对每一列测量内容宽度；千列级表格会导致加载后界面长时间卡住。
_MAX_COLUMNS_FOR_AUTO_RESIZE = 64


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
    从 VFS 读取字节并展示为可编辑表格；列配置保存在节点 ``extra`` 中。

    **Excel（.xlsx / .xlsm）**：首行为列名；数据中含 Excel 标记为隐藏的列仍加载到模型（表格视图侧隐藏），
    列配置中的「隐藏」亦仅影响表格显示；单元格常量编辑后立即反映到表格，
    公式格编辑后仍显示 Excel 缓存值直至重算；**保存**若含公式会自动调用 Excel 重算并刷新（与「用 Excel 重算公式」相同），
    亦可在保存前手动重算；保存时以 openpyxl 写回当前表（保留其它表），
    重算依赖本机 Excel + xlwings（重算在后台线程执行，不阻塞界面）。
    """

    def __init__(
        self,
        node_id: str,
        vfs: VirtualFsService,
        host: QWidget,
        parent: QWidget | None = None,
        *,
        initial_sheet_name: str | None = None,
    ) -> None:
        super().__init__(parent)
        self._node_id = node_id
        self._vfs = vfs
        self._host = host
        self._signals: AppSignals | None = getattr(host, "signals", None)
        self._ss = SpreadsheetService()
        self._initial_sheet_name = initial_sheet_name.strip() if initial_sheet_name else None

        node = vfs.get(node_id)
        self._file_name = node.name if node is not None else node_id
        self._raw: bytes = b""
        self._file_format = ""
        self._visible_columns: set[str] = set()
        self._editable_columns: set[str] = set()
        self._template_column: str | None = None
        self._output_column: str | None = None
        self._batch_worker: BatchDocxGenerationWorker | None = None
        self._recalc_worker: ExcelRecalcWorker | None = None
        self._visible_excel_cols: list[int] = []
        self._excel_hidden_column_indices: set[int] = set()
        self._formula_results_may_be_stale = False

        self._setup_ui()
        self._load_file()

    def _emit_status(self, message: str, timeout_ms: int = 3000) -> None:
        if self._signals is not None:
            self._signals.status_message.emit(message, timeout_ms)

    def _setup_ui(self) -> None:
        layout = QVBoxLayout(self)
        layout.setContentsMargins(4, 4, 4, 4)
        layout.setSpacing(4)

        top = QHBoxLayout()
        self._sheet_label = QLabel("工作表:")
        top.addWidget(self._sheet_label)
        self._sheet_combo = QComboBox()
        self._sheet_combo.setMinimumWidth(150)
        self._sheet_combo.currentTextChanged.connect(self._on_sheet_changed)
        top.addWidget(self._sheet_combo)
        top.addSpacing(16)

        self._search = QLineEdit()
        self._search.setPlaceholderText("搜索…")
        self._search.setClearButtonEnabled(True)
        self._search.setMaximumWidth(250)
        self._search.textChanged.connect(self._on_search)
        top.addWidget(self._search)
        top.addStretch()

        self._config_btn = QPushButton("列配置")
        self._config_btn.setToolTip("配置显示列与可编辑列")
        self._config_btn.clicked.connect(self._show_column_config)
        top.addWidget(self._config_btn)

        self._save_btn = QPushButton("保存")
        self._save_btn.setProperty("primary", True)
        self._save_btn.clicked.connect(self.save)
        top.addWidget(self._save_btn)

        self._recalc_btn_label = "用 Excel 重算公式"
        self._recalc_btn = QPushButton(self._recalc_btn_label)
        self._recalc_btn.setToolTip(
            "使用本机 Microsoft Excel 重算公式并刷新单元格显示（需安装 Excel 与 xlwings）；"
            "重算在后台进行，不阻塞界面。"
        )
        self._recalc_btn.clicked.connect(self._on_refresh_formulas)
        self._recalc_btn.setVisible(False)
        top.addWidget(self._recalc_btn)

        self._gen_btn = QPushButton("生成文档")
        self._gen_btn.setVisible(False)
        self._gen_btn.clicked.connect(self._on_batch_generate)
        top.addWidget(self._gen_btn)
        layout.addLayout(top)

        self._model = DataFrameTableModel()
        self._proxy = QSortFilterProxyModel()
        self._proxy.setSourceModel(self._model)
        self._proxy.setFilterCaseSensitivity(Qt.CaseSensitivity.CaseInsensitive)
        self._proxy.setFilterKeyColumn(-1)

        self._table = QTableView()
        self._table.setModel(self._proxy)
        self._table.setAlternatingRowColors(True)
        self._table.setSortingEnabled(True)
        self._table.horizontalHeader().setSectionResizeMode(QHeaderView.ResizeMode.Interactive)
        self._table.setVerticalHeader(_RowSelectionHeader(self._model, self._table))
        self._table.horizontalHeader().setDefaultSectionSize(120)
        self._table.horizontalHeader().setStretchLastSection(True)
        self._table.verticalHeader().setDefaultSectionSize(28)
        self._table.setSelectionBehavior(QTableView.SelectionBehavior.SelectItems)
        self._table.horizontalHeader().setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
        self._table.horizontalHeader().customContextMenuRequested.connect(self._header_context_menu)

        self._model.dataChanged.connect(lambda *_: self._update_status())
        self._model.modelReset.connect(self._refresh_batch_generate_ui)
        self._model.headerDataChanged.connect(lambda *_: self._on_header_state_changed())

        self._setup_corner_toggle_button()
        layout.addWidget(self._table)

        self._status = QLabel()
        self._status.setProperty("secondary", True)
        layout.addWidget(self._status)

    @property
    def node_id(self) -> str:
        return self._node_id

    @property
    def is_dirty(self) -> bool:
        return self._model.is_dirty

    def _load_file(self) -> None:
        try:
            self._raw = self._vfs.read_file_bytes(self._node_id)
        except Exception as e:  # noqa: BLE001
            QMessageBox.warning(self, "打开失败", f"无法读取文件:\n{e}")
            return

        self._file_format = self._ss.detect_format_from_name(self._file_name)
        if not self._file_format:
            QMessageBox.warning(self, "打开失败", f"不支持的扩展名: {self._file_name}")
            return

        sheets = self._ss.get_sheet_names_from_bytes(self._raw, name=self._file_name)
        self._sheet_combo.blockSignals(True)
        self._sheet_combo.clear()
        self._sheet_combo.addItems(sheets)
        self._sheet_combo.blockSignals(False)

        is_workbook = self._file_format in {".xlsx", ".xlsm"}
        if is_workbook:
            self.setProperty("fx_workbook_node_id", self._node_id)

        # 从树「工作表」虚拟行打开时固定单表编辑，不提供工作表切换器（与双击整个 .xlsx 区分）
        hide_sheet_switcher = is_workbook and self._initial_sheet_name is not None
        show_sheet_switcher = is_workbook and len(sheets) > 1 and not hide_sheet_switcher
        self._sheet_combo.setVisible(show_sheet_switcher)
        self._sheet_label.setVisible(show_sheet_switcher)
        self._recalc_btn.setVisible(is_workbook)

        pick = 0
        if is_workbook and self._initial_sheet_name:
            found = self._sheet_combo.findText(self._initial_sheet_name)
            if found >= 0:
                pick = found

        if sheets:
            self._sheet_combo.blockSignals(True)
            self._sheet_combo.setCurrentIndex(pick)
            self._sheet_combo.blockSignals(False)
            self._load_sheet(self._sheet_combo.currentText())

    def focus_sheet(self, sheet_name: str) -> bool:
        """
        切换到已加载工作簿中的指定工作表。

        与主界面下拉框切换相同，走 ``SpreadsheetService.load_sheet_from_bytes``（首行表头等）。
        """
        idx = self._sheet_combo.findText(sheet_name)
        if idx < 0:
            return False
        self._sheet_combo.blockSignals(True)
        self._sheet_combo.setCurrentIndex(idx)
        self._sheet_combo.blockSignals(False)
        self._load_sheet(sheet_name)
        return True

    def _on_sheet_changed(self, sheet_name: str) -> None:
        if sheet_name:
            self._load_sheet(sheet_name)

    def _load_sheet(self, sheet_name: str) -> None:
        try:
            if self._file_format in {".xlsx", ".xlsm"}:
                df, fg, vis = load_sheet_display_and_formula_state(
                    self._raw,
                    sheet_name=sheet_name,
                    name=self._file_name,
                    file_format_hint=self._file_format,
                )
                self._visible_excel_cols = vis
                self._model.set_dataframe(df, formula_grid=fg)
                hidden_raw = excel_hidden_column_0based_indexes_bytes(self._raw, sheet_name)
                nc = len(df.columns)
                self._excel_hidden_column_indices = {i for i in hidden_raw if 0 <= i < nc}
                if self._formula_results_may_be_stale:
                    self._model.mark_all_formula_cells_stale()
            else:
                self._visible_excel_cols = []
                self._excel_hidden_column_indices = set()
                df = self._ss.load_sheet_from_bytes(
                    self._raw,
                    name=self._file_name,
                    sheet_name=sheet_name,
                    file_format_hint=self._file_format,
                )
                self._model.set_dataframe(df)
            self._load_column_config_from_extra()
            self._emit_status(f"已加载: {self._file_name} / {sheet_name}")
            if self._file_format in {".xlsx", ".xlsm"}:
                self.setProperty("fx_sheet_name", sheet_name)
                self._sync_workbook_tab_caption(sheet_name)
            self._refresh_batch_generate_ui()
            self._schedule_table_view_refresh()
        except Exception as e:  # noqa: BLE001
            QMessageBox.warning(self, "加载失败", f"无法加载数据:\n{e}")

    def _schedule_table_view_refresh(self) -> None:
        """表模型重置后在下一事件循环刷新表头、列宽与 viewport，避免部分 Qt 时序下只显示垂直表头。"""
        self._proxy.invalidate()
        self._table.clearSelection()
        QTimer.singleShot(0, self._refresh_table_view_after_load)

    def _refresh_table_view_after_load(self) -> None:
        """加载后刷新视图；宽表不使用 ``resizeColumnsToContents``，避免千列级逐列测量。"""
        self._table.setUpdatesEnabled(False)
        try:
            self._table.doItemsLayout()
            self._table.horizontalHeader().viewport().update()
            self._table.verticalHeader().viewport().update()
            col_count = self._model.columnCount()
            if col_count <= _MAX_COLUMNS_FOR_AUTO_RESIZE:
                self._table.resizeColumnsToContents()
            self._table.updateGeometry()
            self._table.viewport().update()
            self._update_corner_toggle_geometry()
        finally:
            self._table.setUpdatesEnabled(True)

    def _model_has_any_formula(self) -> bool:
        """当前模型中是否存在公式单元格（用于保存后自动触发 Excel 重算）。"""
        for row in self._model.formula_grid:
            for cell in row:
                if cell:
                    return True
        return False

    def _begin_excel_recalc_worker(
        self,
        merged_workbook: bytes,
        sheet_name: str,
        *,
        status_while_running: str = "正在使用 Excel 重算公式…",
        finished_status_message: str | None = None,
        on_busy_status: str | None = None,
    ) -> bool:
        """
        启动 Excel 后台重算线程。

        Args:
            merged_workbook: 待落盘并由 Excel 打开的完整工作簿字节。
            status_while_running: 任务开始时写入状态栏的文案。
            finished_status_message: 成功结束时的状态栏文案；``None`` 表示使用默认提示。
            on_busy_status: 已有重算任务时改为发送该状态栏文案（不弹窗）；``None`` 则弹出「请稍候」对话框。

        Returns:
            是否已成功启动新任务。
        """
        if self._recalc_worker is not None and self._recalc_worker.isRunning():
            if on_busy_status:
                self._emit_status(on_busy_status, 5000)
            else:
                QMessageBox.information(self, "请稍候", "Excel 重算任务正在运行。")
            return False
        suffix = Path(self._file_name).suffix.lower() or ".xlsx"
        worker = ExcelRecalcWorker(merged_workbook, temp_suffix=suffix, parent=self)
        self._recalc_worker = worker
        self._recalc_btn.setEnabled(False)
        self._recalc_btn.setText("重算中…")
        self._emit_status(status_while_running, 0)

        def _on_ok(b: bytes) -> None:
            self._on_excel_recalc_finished_ok(b, sheet_name, status_message=finished_status_message)

        worker.finished_ok.connect(_on_ok)
        worker.failed.connect(self._on_excel_recalc_failed)
        worker.finished.connect(self._on_excel_recalc_worker_finished)
        worker.start()
        return True

    def _on_refresh_formulas(self) -> None:
        """将当前编辑合并进工作簿字节，在后台线程调用 Excel 重算后再回到主线程写回 VFS 并刷新表。"""
        if self._file_format not in {".xlsx", ".xlsm"}:
            return
        sheet = self._sheet_combo.currentText()
        if not sheet or not self._visible_excel_cols:
            QMessageBox.information(self, "刷新公式", "当前无法解析 Excel 列映射，请重新打开该工作簿。")
            return
        df = self._model.dataframe
        fg = self._model.formula_grid
        keep_vba = self._file_format == ".xlsm"
        try:
            dirty_cells = set(self._model.dirty_cells())
            merged = (
                apply_sheet_patch_edits_to_workbook_bytes(
                    self._raw,
                    sheet,
                    df,
                    fg,
                    self._visible_excel_cols,
                    dirty_cells,
                    keep_vba=keep_vba,
                )
                if dirty_cells
                else self._raw
            )
        except Exception as e:  # noqa: BLE001
            QMessageBox.warning(self, "刷新公式", f"写回工作簿失败：\n{e}")
            return

        self._begin_excel_recalc_worker(merged, sheet)

    def _on_excel_recalc_finished_ok(
        self,
        new_bytes: bytes,
        sheet_name: str,
        *,
        status_message: str | None = None,
    ) -> None:
        """主线程：将重算后的工作簿写回 VFS 并刷新当前表。"""
        try:
            self._vfs.write_file_bytes(self._node_id, new_bytes)
            self._raw = new_bytes
            self._formula_results_may_be_stale = False
            self._load_sheet(sheet_name)
            self._emit_status(status_message or "已用 Excel 重算公式并写入工作区", 4500)
        except Exception as e:  # noqa: BLE001
            QMessageBox.warning(self, "刷新公式", f"已重算，但写回虚拟目录失败：\n{e}")

    def _on_excel_recalc_failed(self, message: str) -> None:
        if self._model_has_any_formula():
            self._formula_results_may_be_stale = True
            self._model.mark_all_formula_cells_stale()
        QMessageBox.warning(
            self,
            "刷新公式失败",
            f"{message}\n\n请确认已安装 Microsoft Excel，且 xlwings 可用。",
        )

    def _on_excel_recalc_worker_finished(self) -> None:
        """线程结束：恢复按钮与引用（成功或失败均调用）。"""
        self._recalc_worker = None
        self._recalc_btn.setEnabled(True)
        self._recalc_btn.setText(self._recalc_btn_label)

    def reload_from_vfs(self) -> None:
        """关联程序已将临时文件保存并由主窗口写回 VFS 后，用新字节刷新当前表格。"""
        try:
            self._raw = self._vfs.read_file_bytes(self._node_id)
        except Exception as e:  # noqa: BLE001
            QMessageBox.warning(self, "刷新失败", f"无法读取工作区文件:\n{e}")
            return
        self._formula_results_may_be_stale = False
        sheet = self._sheet_combo.currentText()
        if sheet:
            self._load_sheet(sheet)
        self._emit_status("已从外部编辑更新表格", 3500)

    def _sync_workbook_tab_caption(self, sheet_name: str) -> None:
        """多工作表时 Tab 标题为「文件名 — 表名」，与树中双击子表打开同一策略。"""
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
            self._apply_column_config(cols, cols)
            return
        v = cfg.get("visible_columns")
        e = cfg.get("editable_columns")
        visible = [str(x) for x in v] if isinstance(v, list) else cols
        editable = [str(x) for x in e] if isinstance(e, list) else cols
        self._apply_column_config(visible, editable)

    def _column_config_for_current_sheet(self, raw_cfg: object, cols: list[str]) -> dict | None:
        """
        解析当前 sheet 的列配置。

        Excel 工作簿多个 sheet 共享同一个 VFS 节点，旧版 node-level 配置会把 A sheet 的列配置误套到
        B sheet，导致所有列被隐藏。新版按 sheet 名隔离；旧配置仅在列名与当前 sheet 有交集时兼容使用。
        """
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
        """旧配置兼容：至少有一个配置列存在于当前实际列时才认为可复用。"""
        col_set = set(cols)
        for key in ("visible_columns", "editable_columns"):
            values = cfg.get(key)
            if isinstance(values, list) and any(str(v) in col_set for v in values):
                return True
        return False

    def _save_column_config_patch(self, visible_columns: list[str], editable_columns: list[str]) -> None:
        cfg = {
            "visible_columns": list(visible_columns),
            "editable_columns": list(editable_columns),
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
        """
        将当前 DataFrame 写回 VFS（按文件名扩展名选择编码）。

        Excel 补丁保存成功后，若当前表含有公式单元格，会自动启动与本页「用 Excel 重算公式」相同的
        后台任务，避免用户再次手动点击刷新。
        """
        if not self._model.is_dirty:
            self._emit_status("没有需要保存的更改", 2000)
            return

        ext = Path(self._file_name).suffix.lower()
        df = self._model.dataframe

        if ext in {".xlsx", ".xlsm"}:
            sheet = self._sheet_combo.currentText()
            if not sheet:
                QMessageBox.warning(self, "保存失败", "未选择工作表。")
                return
            if not self._visible_excel_cols:
                QMessageBox.warning(self, "保存失败", "无法解析 Excel 列映射，请重新加载该表。")
                return
            dirty_cells = set(self._model.dirty_cells())
            if not dirty_cells:
                self._emit_status("没有需要保存的更改", 2000)
                return
            try:
                new_bytes = apply_sheet_patch_edits_to_workbook_bytes(
                    self._raw,
                    sheet,
                    df,
                    self._model.formula_grid,
                    self._visible_excel_cols,
                    dirty_cells,
                    keep_vba=(ext == ".xlsm"),
                )
            except Exception as e:  # noqa: BLE001
                QMessageBox.critical(self, "保存失败", str(e))
                return
            try:
                self._vfs.write_file_bytes(self._node_id, new_bytes)
                self._raw = new_bytes
                self._model.set_dirty(False)
                if self._model_has_any_formula():
                    started = self._begin_excel_recalc_worker(
                        new_bytes,
                        sheet,
                        status_while_running="已保存，正在使用 Excel 重算公式…",
                        finished_status_message="已保存并已用 Excel 重算公式",
                        on_busy_status="已保存；Excel 重算任务仍在运行，完成后将自动刷新",
                    )
                    if not started:
                        self._formula_results_may_be_stale = True
                        self._model.mark_all_formula_cells_stale()
                else:
                    self._formula_results_may_be_stale = False
                    self._emit_status("已保存", 2500)
                self._update_status()
            except Exception as e:  # noqa: BLE001
                QMessageBox.critical(self, "保存失败", str(e))
            return

        try:
            if ext == ".parquet":
                data = self._ss.dataframe_to_parquet_bytes(df)
            elif ext == ".csv":
                data = self._ss.dataframe_to_csv_bytes(df)
            elif ext == ".json":
                text = df.to_json(orient="records", force_ascii=False, indent=2)
                data = text.encode("utf-8")
            else:
                QMessageBox.warning(self, "保存失败", f"不支持的保存格式: {ext or '(无扩展名)'}")
                return

            self._vfs.write_file_bytes(self._node_id, data)
            self._raw = data
            self._model.set_dirty(False)
            self._emit_status("已保存", 2500)
            self._update_status()
        except Exception as e:  # noqa: BLE001
            QMessageBox.critical(self, "保存失败", str(e))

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
        act_sort_asc = menu.addAction("升序排列")
        act_sort_desc = menu.addAction("降序排列")
        menu.addSeparator()
        act_auto_fit = menu.addAction("自适应列宽")
        act_auto_fit_all = menu.addAction("自适应所有列宽")

        action = menu.exec(self._table.horizontalHeader().mapToGlobal(pos))
        if action == act_sort_asc:
            self._table.sortByColumn(col, Qt.SortOrder.AscendingOrder)
        elif action == act_sort_desc:
            self._table.sortByColumn(col, Qt.SortOrder.DescendingOrder)
        elif action == act_auto_fit:
            self._table.resizeColumnToContents(col)
        elif action == act_auto_fit_all:
            ncols = self._model.columnCount()
            if ncols > _MAX_COLUMNS_FOR_AUTO_RESIZE:
                self._emit_status(
                    f"当前共 {ncols} 列，超过自适应列宽建议上限（{_MAX_COLUMNS_FOR_AUTO_RESIZE} 列），"
                    "已跳过以免界面长时间无响应。可对单列使用「自适应列宽」。",
                    7000,
                )
            else:
                self._table.resizeColumnsToContents()

    def _show_column_config(self) -> None:
        if self._model.dataframe.empty:
            return
        columns = list(self._model.dataframe.columns)
        visible = self._current_dialog_visible_columns(columns)
        editable = self._current_editable_columns(columns)

        dialog = ColumnConfigDialog(columns, list(visible), editable, self)
        if dialog.exec():
            vis = dialog.visible_columns
            ed = dialog.editable_columns
            self._save_column_config_patch(vis, ed)
            self._apply_column_config(vis, ed)
            self._emit_status("列配置已保存", 2000)

    def _workspace_root_from_host(self) -> Path | None:
        """主窗口 :class:`CatalogBinding` 上的工作区磁盘根（供模板子文档/图片路径解析）。"""
        binding = getattr(self._host, "_binding", None)
        if binding is None:
            return None
        root = getattr(binding, "workspace_root", None)
        return Path(root).resolve() if root is not None else None

    def _clear_batch_worker(self) -> None:
        self._batch_worker = None

    def _on_batch_done(self, task_id: str, result: BatchDocxBatchResult) -> None:
        sb = getattr(self._host, "status_bar", None)
        total_rows = result.success + result.skipped + result.failed
        text = f"成功 {result.success}，跳过 {result.skipped}，失败 {result.failed}"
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
        if result.errors:
            detail = "\n".join(f"数据行 {i + 1}: {err}" for i, err in result.errors[:12])
            more = "\n…" if len(result.errors) > 12 else ""
            QMessageBox.warning(self, "批量生成", f"{text}\n\n{detail}{more}")
        elif result.success == 0 and result.skipped == 0:
            QMessageBox.warning(self, "批量生成", "未生成任何文件，请检查模板列与勾选行。")
        else:
            QMessageBox.information(self, "批量生成", text)

    def _on_batch_failed(self, task_id: str, message: str) -> None:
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
        """
        生成按钮与任务标题中的「逻辑表名」：当前工作表/工作簿 sheet 名。

        单表格式（如 CSV）下组合框可能为空，回退为数据文件名（不含扩展名）。
        """
        name = self._sheet_combo.currentText().strip()
        if name:
            return name
        return Path(self._file_name).stem

    def _default_output_parent_id(self) -> str:
        """生成结果默认写入数据文件节点所在父虚拟目录（不再弹出输出位置选择）。"""
        node = self._vfs.get(self._node_id)
        if node is None:
            return ROOT_NODE_ID
        return node.parent_id if node.parent_id is not None else ROOT_NODE_ID

    def _build_generate_button_text(self) -> str:
        """「生成{当前表名}文档」；过长时省略（表名取自当前 sheet，而非工作簿文件名）。"""
        full = f"生成{self._current_sheet_name_for_generation_ui()}文档"
        metrics = QFontMetrics(self.font())
        return metrics.elidedText(full, Qt.TextElideMode.ElideRight, 180)

    def _refresh_batch_generate_ui(self) -> None:
        """须同时存在模板列与「保存文件名」列；列是否隐藏仅影响表格展示，不影响模板/生成判定。"""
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
                f"需含「{tc}」与「{OUTPUT_FILENAME_COLUMN}」列（存在于数据中即可，列隐藏不影响）；"
                f"「{OUTPUT_FILENAME_COLUMN}」可为相对输出目录的子路径或文件名；"
                "生成结果默认落在数据文件所在虚拟目录；若目标已有同名文件将提示选择本次策略（默认与「编辑 → 全局设置」一致）。\n"
                "子文档/图片列规则同 py-tplx。"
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
        """刷新底部行列统计、脏标记、筛选与勾选摘要。"""
        df = self._model.dataframe
        dirty = "（已修改）" if self._model.is_dirty else ""
        filtered = ""
        if self._proxy.rowCount() != self._model.rowCount():
            filtered = f"  |  筛选显示: {self._proxy.rowCount()} 行"
        visible = ""
        if self._visible_columns:
            visible = f"  |  显示列: {len(self._visible_columns)}"
        checked = f"  |  已勾选: {self._model.checked_count()} / {self._model.rowCount()}"
        stale = ""
        if self._model.stale_formula_count() > 0:
            stale = f"  |  公式待刷新: {self._model.stale_formula_count()}"
        self._status.setText(f"{len(df)} 行 × {len(df.columns)} 列{dirty}{filtered}{visible}{checked}{stale}")

    def _toggle_all_rows(self) -> None:
        should_check_all = self._model.checked_count() != self._model.rowCount()
        self._model.set_all_checked(should_check_all)
        self._update_corner_toggle_geometry()
        self._emit_status("已全选当前数据" if should_check_all else "已取消全选", 2000)
        self._update_status()

    def _on_header_state_changed(self) -> None:
        self._update_corner_toggle_geometry()
        self._update_status()

    def _apply_column_config(self, visible_columns: list[str], editable_columns: list[str]) -> None:
        all_columns = [str(c) for c in self._model.dataframe.columns]
        all_set = set(all_columns)
        visible_set = {str(c) for c in visible_columns if str(c) in all_set}
        editable_set = {str(c) for c in editable_columns if str(c) in all_set}
        if not visible_set and all_columns:
            visible_set = set(all_columns)
        if not editable_set and all_columns:
            editable_set = set(all_columns)
        self._visible_columns = visible_set
        self._editable_columns = editable_set
        self._model.set_editable_columns(editable_set)
        hidden_columns = []
        self._table.setUpdatesEnabled(False)
        try:
            for index, column_name in enumerate(all_columns):
                user_hidden = column_name not in visible_set
                excel_hidden = index in self._excel_hidden_column_indices
                if user_hidden or excel_hidden:
                    hidden_columns.append(column_name)
                self._table.setColumnHidden(index, user_hidden or excel_hidden)
        finally:
            self._table.setUpdatesEnabled(True)
        logger.debug("hidden: {}->{}/{}", hidden_columns, len(hidden_columns), len(all_columns))
        self._refresh_batch_generate_ui()

    def _current_dialog_visible_columns(self, columns: list[str]) -> list[str]:
        if not self._visible_columns:
            return [str(c) for c in columns]
        return [str(c) for c in columns if str(c) in self._visible_columns]

    def _current_editable_columns(self, columns: list[str]) -> list[str]:
        if not self._editable_columns:
            return [str(c) for c in columns]
        return [c for c in columns if str(c) in self._editable_columns]


__all__ = ["SpreadsheetTab"]
