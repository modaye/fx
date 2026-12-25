"""本地数据文件导入：预览工作表，Excel 与「导入文件」一致整本入库并配置树中可见 sheet。"""

from __future__ import annotations

from pathlib import Path

import openpyxl
import pandas as pd
from PySide6.QtCore import QAbstractTableModel, QModelIndex, Qt
from PySide6.QtWidgets import (
    QDialog,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QListWidget,
    QListWidgetItem,
    QMessageBox,
    QPushButton,
    QSplitter,
    QTableView,
    QVBoxLayout,
    QWidget,
)

from fx.core.document.excel.service import SpreadsheetService
from fx.core.document.excel.metadata import (
    excel_import_file_extra,
    is_workbook_filename,
    list_sheet_names_from_path,
)
from fx.core.vfs.service import VirtualFsService
from fx.ui.dialogs.accept_reject_buttons import add_accept_reject_buttons
from fx.ui.user_preferences import read_file_conflict_strategy


class _PreviewTableModel(QAbstractTableModel):
    """只读预览用表格模型（最多 100 行）。"""

    MAX_PREVIEW_ROWS = 100

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._df: pd.DataFrame | None = None

    def set_dataframe(self, df: pd.DataFrame | None) -> None:
        self.beginResetModel()
        if df is not None and len(df) > self.MAX_PREVIEW_ROWS:
            self._df = df.head(self.MAX_PREVIEW_ROWS)
        else:
            self._df = df
        self.endResetModel()

    def rowCount(self, parent: QModelIndex = QModelIndex()) -> int:  # noqa: N802
        del parent
        return len(self._df) if self._df is not None else 0

    def columnCount(self, parent: QModelIndex = QModelIndex()) -> int:  # noqa: N802
        del parent
        return len(self._df.columns) if self._df is not None else 0

    def data(self, index: QModelIndex, role: int = Qt.ItemDataRole.DisplayRole) -> object:  # noqa: N802
        if not index.isValid() or self._df is None:
            return None
        if role == Qt.ItemDataRole.DisplayRole:
            val = self._df.iloc[index.row(), index.column()]
            if pd.isna(val):
                return ""
            return str(val)
        return None

    def headerData(  # noqa: N802
        self,
        section: int,
        orientation: Qt.Orientation,
        role: int = Qt.ItemDataRole.DisplayRole,
    ) -> object:
        if self._df is None or role != Qt.ItemDataRole.DisplayRole:
            return None
        if orientation == Qt.Orientation.Horizontal:
            return str(self._df.columns[section])
        return str(section + 1)


class DataImportDialog(QDialog):
    """
    导入数据与当前 Excel 策略一致：

    - **.xlsx / .xlsm**：整本文件写入虚拟目录；左侧勾选决定在**目录树**中显示哪些工作表
     （写入 ``extra[excel_visible_sheets]``，与 ``import_local_path`` 相同）。
    - **其他类型**（如 .csv / .json / .parquet）：按原文件字节复制，不转换为 Parquet。
    """

    def __init__(
        self,
        files: list[Path],
        vfs: VirtualFsService,
        parent_id: str,
        *,
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self._files = files
        self._vfs = vfs
        self._parent_id = parent_id
        self._ss = SpreadsheetService()
        self._result_ids: list[str] = []
        self._df_cache: dict[tuple[str, str | None], pd.DataFrame] = {}

        self.setWindowTitle("导入数据 — 预览")
        self.setMinimumSize(800, 500)
        self.resize(900, 550)
        self._setup_ui()
        self._load_files()

    def _setup_ui(self) -> None:
        layout = QVBoxLayout(self)

        self._info = QLabel()
        self._info.setProperty("secondary", True)
        layout.addWidget(self._info)

        splitter = QSplitter(Qt.Orientation.Horizontal)

        left = QWidget()
        left_layout = QVBoxLayout(left)
        left_layout.setContentsMargins(0, 0, 0, 0)
        left_header = QLabel("工作表 / 文件")
        left_header.setProperty("heading", True)
        left_layout.addWidget(left_header)

        self._sheet_list = QListWidget()
        self._sheet_list.currentRowChanged.connect(self._on_sheet_selected)
        left_layout.addWidget(self._sheet_list)

        hint = QLabel(
            "Excel：勾选的工作表将显示在左侧目录树中（文件仍为完整工作簿）。\n"
            "其他格式：勾选表示导入该文件。"
        )
        hint.setProperty("secondary", True)
        hint.setWordWrap(True)
        left_layout.addWidget(hint)

        btn_row = QHBoxLayout()
        btn_all = QPushButton("全选")
        btn_all.clicked.connect(lambda: self._set_all_checked(True))
        btn_none = QPushButton("全不选")
        btn_none.clicked.connect(lambda: self._set_all_checked(False))
        btn_row.addWidget(btn_all)
        btn_row.addWidget(btn_none)
        btn_row.addStretch()
        left_layout.addLayout(btn_row)

        left.setMaximumWidth(280)
        splitter.addWidget(left)

        right = QWidget()
        right_layout = QVBoxLayout(right)
        right_layout.setContentsMargins(0, 0, 0, 0)
        right_header = QLabel("数据预览")
        right_header.setProperty("heading", True)
        right_layout.addWidget(right_header)

        self._preview_model = _PreviewTableModel()
        self._preview_table = QTableView()
        self._preview_table.setModel(self._preview_model)
        self._preview_table.setAlternatingRowColors(True)
        self._preview_table.horizontalHeader().setSectionResizeMode(QHeaderView.ResizeMode.Interactive)
        self._preview_table.horizontalHeader().setDefaultSectionSize(100)
        self._preview_table.horizontalHeader().setStretchLastSection(True)
        self._preview_table.verticalHeader().setDefaultSectionSize(24)
        self._preview_table.setEditTriggers(QTableView.EditTrigger.NoEditTriggers)
        right_layout.addWidget(self._preview_table)

        self._preview_status = QLabel()
        self._preview_status.setProperty("secondary", True)
        right_layout.addWidget(self._preview_status)

        splitter.addWidget(right)
        splitter.setSizes([220, 600])
        layout.addWidget(splitter)

        target_label = QLabel("保存到当前目录（与「导入文件」相同落点规则）")
        target_label.setProperty("secondary", True)
        layout.addWidget(target_label)

        self._import_btn, _cancel_btn = add_accept_reject_buttons(
            layout,
            self,
            on_accept=self._do_import,
            on_reject=self.reject,
            accept_text="导入",
        )

    def _load_files(self) -> None:
        file_names = [f.name for f in self._files]
        self._info.setText(f"已选择: {', '.join(file_names)}")

        for fpath in self._files:
            if is_workbook_filename(fpath.name):
                try:
                    wb = openpyxl.load_workbook(str(fpath), read_only=True)
                    sheets = list(wb.sheetnames)
                    wb.close()
                except Exception:  # noqa: BLE001
                    sheets = []

                for sheet_name in sheets:
                    item = QListWidgetItem(f"  {sheet_name}")
                    item.setCheckState(Qt.CheckState.Checked)
                    item.setData(Qt.ItemDataRole.UserRole, (str(fpath), sheet_name))
                    self._sheet_list.addItem(item)
                    if sheet_name == sheets[0]:
                        self._ensure_loaded(str(fpath), sheet_name)

                if sheets:
                    first_idx = self._sheet_list.count() - len(sheets)
                    header_item = QListWidgetItem(fpath.stem)
                    header_item.setFlags(Qt.ItemFlag.ItemIsEnabled)
                    header_item.setData(Qt.ItemDataRole.UserRole, None)
                    self._sheet_list.insertItem(first_idx, header_item)
            else:
                item = QListWidgetItem(fpath.name)
                item.setCheckState(Qt.CheckState.Checked)
                item.setData(Qt.ItemDataRole.UserRole, (str(fpath), None))
                self._sheet_list.addItem(item)
                self._ensure_loaded(str(fpath), None)

        for i in range(self._sheet_list.count()):
            item = self._sheet_list.item(i)
            if item.data(Qt.ItemDataRole.UserRole) is not None:
                self._sheet_list.setCurrentRow(i)
                break

    def _ensure_loaded(self, file_path: str, sheet_name: str | None) -> pd.DataFrame | None:
        key = (file_path, sheet_name)
        if key in self._df_cache:
            return self._df_cache[key]

        try:
            p = Path(file_path)
            if is_workbook_filename(p.name) and sheet_name is None:
                return None
            df = self._ss.load_sheet(p, sheet_name, None)
            self._df_cache[key] = df
            return df
        except Exception:  # noqa: BLE001
            return None

    def _on_sheet_selected(self, row: int) -> None:
        if row < 0:
            self._preview_model.set_dataframe(None)
            self._preview_status.setText("")
            return

        item = self._sheet_list.item(row)
        entry = item.data(Qt.ItemDataRole.UserRole)
        if entry is None:
            return

        file_path, sheet_name = entry
        df = self._ensure_loaded(file_path, sheet_name)
        if df is not None:
            self._preview_model.set_dataframe(df)
            total = len(df)
            shown = min(total, _PreviewTableModel.MAX_PREVIEW_ROWS)
            extra = f"（显示前 {shown} 行）" if total > shown else ""
            self._preview_status.setText(f"{total} 行 × {len(df.columns)} 列 {extra}")
            self._preview_table.resizeColumnsToContents()
        else:
            self._preview_model.set_dataframe(None)
            self._preview_status.setText("无法加载数据")

    def _set_all_checked(self, checked: bool) -> None:
        state = Qt.CheckState.Checked if checked else Qt.CheckState.Unchecked
        for i in range(self._sheet_list.count()):
            item = self._sheet_list.item(i)
            if item.data(Qt.ItemDataRole.UserRole) is not None:
                item.setCheckState(state)

    def _collect_workbook_checked_sheets(self) -> dict[str, list[str]]:
        """本地路径 str → 勾选的要显示在树中的工作表名列表。"""
        out: dict[str, list[str]] = {}
        for i in range(self._sheet_list.count()):
            item = self._sheet_list.item(i)
            entry = item.data(Qt.ItemDataRole.UserRole)
            if entry is None:
                continue
            fp, sheet_name = entry
            if sheet_name is None:
                continue
            if item.checkState() != Qt.CheckState.Checked:
                continue
            out.setdefault(fp, []).append(str(sheet_name))
        return out

    def _workbook_all_sheets(self, path: Path) -> list[str] | None:
        """导入当时工作簿里的全部工作表名，用来区分用户排除与后来新增。"""
        try:
            return list_sheet_names_from_path(path)
        except Exception:  # noqa: BLE001
            return None

    def _do_import(self) -> None:
        imported_ids: list[str] = []

        workbook_selections = self._collect_workbook_checked_sheets()
        processed_workbook_paths: set[str] = set()

        for fp_str, visible_sheets in workbook_selections.items():
            p = Path(fp_str)
            if not is_workbook_filename(p.name):
                continue
            if not p.is_file():
                QMessageBox.warning(self, "导入失败", f"文件不存在:\n{fp_str}")
                continue
            if not visible_sheets:
                QMessageBox.warning(self, "导入失败", f"请至少勾选一个工作表：\n{p.name}")
                continue
            try:
                data = p.read_bytes()
            except OSError as e:
                QMessageBox.warning(self, "导入失败", f"读取 {p.name} 失败:\n{e}")
                continue
            extra = excel_import_file_extra(
                p.name,
                list(visible_sheets),
                all_sheet_names=self._workbook_all_sheets(p),
            )
            try:
                dto = self._vfs.write_file_resolving_name_conflict(
                    self._parent_id,
                    p.name,
                    data,
                    extra=extra,
                    conflict=read_file_conflict_strategy(),
                )
            except Exception as e:  # noqa: BLE001
                QMessageBox.warning(self, "导入失败", f"保存 {p.name} 失败:\n{e}")
                continue
            processed_workbook_paths.add(fp_str)
            if dto is None:
                continue
            imported_ids.append(dto.id)

        for i in range(self._sheet_list.count()):
            item = self._sheet_list.item(i)
            entry = item.data(Qt.ItemDataRole.UserRole)
            if entry is None:
                continue
            fp_str, sheet_name = entry
            if sheet_name is not None:
                continue
            if item.checkState() != Qt.CheckState.Checked:
                continue
            p = Path(fp_str)
            if is_workbook_filename(p.name):
                if fp_str in processed_workbook_paths:
                    continue
                QMessageBox.warning(
                    self,
                    "导入失败",
                    f"Excel 文件须通过工作表勾选导入：\n{p.name}",
                )
                continue
            if not p.is_file():
                QMessageBox.warning(self, "导入失败", f"文件不存在:\n{fp_str}")
                continue
            try:
                data = p.read_bytes()
            except OSError as e:
                QMessageBox.warning(self, "导入失败", f"读取 {p.name} 失败:\n{e}")
                continue
            try:
                dto = self._vfs.write_file_resolving_name_conflict(
                    self._parent_id,
                    p.name,
                    data,
                    conflict=read_file_conflict_strategy(),
                )
            except Exception as e:  # noqa: BLE001
                QMessageBox.warning(self, "导入失败", f"保存 {p.name} 失败:\n{e}")
                continue
            if dto is None:
                continue
            imported_ids.append(dto.id)

        self._result_ids = imported_ids
        if imported_ids:
            self.accept()
        else:
            QMessageBox.information(self, "提示", "没有成功导入任何文件")

    @property
    def imported_node_ids(self) -> list[str]:
        return self._result_ids

    @property
    def import_target_parent_id(self) -> str:
        """本次导入写入的父目录节点 id（与构造时 ``parent_id`` 一致）。"""
        return self._parent_id


__all__ = ["DataImportDialog"]
