"""列显示、列宽自适应与可编辑权限配置对话框。"""

from __future__ import annotations

from PySide6.QtCore import Qt
from PySide6.QtWidgets import (
    QCheckBox,
    QDialog,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QLineEdit,
    QPushButton,
    QTableWidget,
    QTableWidgetItem,
    QVBoxLayout,
    QWidget,
)


class ColumnConfigDialog(QDialog):
    """
    勾选「可显示」「可编辑」「列宽自适应」列；支持按关键字过滤列名。

    确定后通过 ``visible_columns`` / ``editable_columns`` / ``autofit_columns`` 读取结果。

    ``visible_only=True`` 时仅配置「可显示」与（可选）「列宽自适应」；
    ``editable_columns`` 与 ``visible_columns`` 相同。
    """

    def __init__(
        self,
        columns: list[str],
        visible_columns: list[str] | None = None,
        editable_columns: list[str] | None = None,
        parent: QWidget | None = None,
        *,
        visible_only: bool = False,
        enable_autofit: bool = False,
        autofit_columns: list[str] | None = None,
    ) -> None:
        super().__init__(parent)
        self.setWindowTitle("列配置")
        self.setMinimumSize(560, 460)
        self._columns = columns
        self._visible_only = visible_only
        self._enable_autofit = enable_autofit and visible_only
        self._visible = set(visible_columns) if visible_columns else set(columns)
        self._editable = set(editable_columns) if editable_columns else None
        if self._enable_autofit:
            if autofit_columns is not None:
                self._autofit = set(autofit_columns)
            else:
                vis_list = [c for c in columns if c in self._visible]
                self._autofit = set(vis_list[:5])
        else:
            self._autofit = set()
        self._result_visible: list[str] = []
        self._result_editable: list[str] = []
        self._result_autofit: list[str] = []
        self._setup_ui()

    def _setup_ui(self) -> None:
        layout = QVBoxLayout(self)

        self._search = QLineEdit()
        self._search.setPlaceholderText("搜索列名…")
        self._search.setClearButtonEnabled(True)
        self._search.textChanged.connect(self._filter_rows)
        layout.addWidget(self._search)

        bulk = QHBoxLayout()
        bulk.addWidget(self._bulk_group_widget("可显示", self._select_all_visible, self._deselect_all_visible))
        if self._enable_autofit:
            bulk.addSpacing(16)
            bulk.addWidget(
                self._bulk_group_widget(
                    "列宽自适应",
                    self._select_all_autofit,
                    self._deselect_all_autofit,
                ),
            )
        if not self._visible_only:
            bulk.addSpacing(16)
            bulk.addWidget(
                self._bulk_group_widget("可编辑", self._select_all_editable, self._deselect_all_editable),
            )
        bulk.addStretch()
        layout.addLayout(bulk)

        ncols = 2
        labels = ["列名", "可显示"]
        if self._enable_autofit:
            ncols = 3
            labels = ["列名", "可显示", "列宽自适应"]
        elif not self._visible_only:
            ncols = 3
            labels = ["列名", "可显示", "可编辑"]

        self._table = QTableWidget(len(self._columns), ncols)
        self._table.setHorizontalHeaderLabels(labels)
        self._table.horizontalHeader().setSectionResizeMode(0, QHeaderView.ResizeMode.Stretch)
        for column in range(1, ncols):
            self._table.horizontalHeader().setSectionResizeMode(column, QHeaderView.ResizeMode.Fixed)
            self._table.setColumnWidth(column, 96)

        for i, col_name in enumerate(self._columns):
            name_item = QTableWidgetItem(col_name)
            name_item.setFlags(name_item.flags() & ~Qt.ItemFlag.ItemIsEditable)
            self._table.setItem(i, 0, name_item)

            self._table.setCellWidget(i, 1, self._create_checkbox_widget(col_name in self._visible))
            if self._enable_autofit:
                can_autofit = col_name in self._visible and col_name in self._autofit
                w = self._create_checkbox_widget(can_autofit)
                self._table.setCellWidget(i, 2, w)
                self._sync_autofit_row_enabled(i)
            elif not self._visible_only:
                self._table.setCellWidget(
                    i,
                    2,
                    self._create_checkbox_widget(self._editable is None or col_name in self._editable),
                )

        layout.addWidget(self._table)

        btns = QHBoxLayout()
        btns.addStretch()
        cancel = QPushButton("取消")
        cancel.clicked.connect(self.reject)
        btns.addWidget(cancel)
        ok = QPushButton("确定")
        ok.setProperty("primary", True)
        ok.clicked.connect(self._accept)
        btns.addWidget(ok)
        layout.addLayout(btns)

        self._connect_visible_autofit_sync()

    @staticmethod
    def _bulk_group_widget(label: str, on_all, on_none) -> QWidget:
        wrap = QWidget()
        row = QHBoxLayout(wrap)
        row.setContentsMargins(0, 0, 0, 0)
        row.addWidget(QLabel(f"{label}："))
        btn_all = QPushButton("全选")
        btn_all.clicked.connect(on_all)
        row.addWidget(btn_all)
        btn_none = QPushButton("取消全选")
        btn_none.clicked.connect(on_none)
        row.addWidget(btn_none)
        return wrap

    def _connect_visible_autofit_sync(self) -> None:
        if not self._enable_autofit:
            return
        for i in range(len(self._columns)):
            vis = self._checkbox_at(i, 1)
            if vis is not None:
                vis.toggled.connect(lambda _checked, row=i: self._sync_autofit_row_enabled(row))

    def _sync_autofit_row_enabled(self, row: int) -> None:
        if not self._enable_autofit:
            return
        vis = self._checkbox_at(row, 1)
        af = self._checkbox_at(row, 2)
        if vis is None or af is None:
            return
        enabled = vis.isChecked()
        af.setEnabled(enabled)
        if not enabled:
            af.setChecked(False)

    def _iter_filtered_rows(self) -> list[int]:
        keyword = self._search.text().strip().lower()
        out: list[int] = []
        for row, col_name in enumerate(self._columns):
            if keyword and keyword not in col_name.lower():
                continue
            out.append(row)
        return out

    def _set_column_checkboxes(self, table_col: int, checked: bool, *, only_filtered: bool = True) -> None:
        rows = self._iter_filtered_rows() if only_filtered else list(range(len(self._columns)))
        for row in rows:
            cb = self._checkbox_at(row, table_col)
            if cb is not None and cb.isEnabled():
                cb.setChecked(checked)

    def _select_all_visible(self) -> None:
        self._set_column_checkboxes(1, True)

    def _deselect_all_visible(self) -> None:
        self._set_column_checkboxes(1, False)
        if self._enable_autofit:
            self._set_column_checkboxes(2, False)

    def _select_all_autofit(self) -> None:
        for row in self._iter_filtered_rows():
            vis = self._checkbox_at(row, 1)
            af = self._checkbox_at(row, 2)
            if vis is not None and af is not None and vis.isChecked():
                af.setChecked(True)

    def _deselect_all_autofit(self) -> None:
        self._set_column_checkboxes(2, False)

    def _select_all_editable(self) -> None:
        self._set_column_checkboxes(2, True)

    def _deselect_all_editable(self) -> None:
        self._set_column_checkboxes(2, False)

    def _accept(self) -> None:
        self._result_visible = []
        self._result_editable = []
        self._result_autofit = []
        for i, col_name in enumerate(self._columns):
            visible_check = self._checkbox_at(i, 1)
            if visible_check and visible_check.isChecked():
                self._result_visible.append(col_name)
            if self._enable_autofit:
                autofit_check = self._checkbox_at(i, 2)
                if (
                    visible_check
                    and visible_check.isChecked()
                    and autofit_check
                    and autofit_check.isChecked()
                ):
                    self._result_autofit.append(col_name)
            elif not self._visible_only:
                editable_check = self._checkbox_at(i, 2)
                if editable_check and editable_check.isChecked():
                    self._result_editable.append(col_name)
        if self._visible_only:
            self._result_editable = list(self._result_visible)
        self.accept()

    def _create_checkbox_widget(self, checked: bool) -> QWidget:
        check = QCheckBox()
        check.setChecked(checked)
        widget = QWidget()
        row = QHBoxLayout(widget)
        row.addWidget(check)
        row.setAlignment(Qt.AlignmentFlag.AlignCenter)
        row.setContentsMargins(0, 0, 0, 0)
        return widget

    def _checkbox_at(self, row: int, column: int) -> QCheckBox | None:
        widget = self._table.cellWidget(row, column)
        if widget is None:
            return None
        return widget.findChild(QCheckBox)

    def _filter_rows(self, text: str) -> None:
        keyword = text.strip().lower()
        for row, col_name in enumerate(self._columns):
            self._table.setRowHidden(row, keyword not in col_name.lower())

    @property
    def visible_columns(self) -> list[str]:
        return self._result_visible

    @property
    def editable_columns(self) -> list[str]:
        return self._result_editable

    @property
    def autofit_columns(self) -> list[str]:
        return self._result_autofit


__all__ = ["ColumnConfigDialog"]
