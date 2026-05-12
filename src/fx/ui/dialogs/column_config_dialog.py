"""列显示与可编辑权限配置对话框。"""

from __future__ import annotations

from PySide6.QtCore import Qt
from PySide6.QtWidgets import (
    QCheckBox,
    QDialog,
    QHBoxLayout,
    QHeaderView,
    QLineEdit,
    QPushButton,
    QTableWidget,
    QTableWidgetItem,
    QVBoxLayout,
    QWidget,
)


class ColumnConfigDialog(QDialog):
    """
    勾选「可显示」「可编辑」列；支持按关键字过滤列名。

    确定后通过 ``visible_columns`` / ``editable_columns`` 读取结果。

    若 ``visible_only=True``（表格只读预览场景），仅配置「可显示」列，不再提供「可编辑」列；
    此时 ``editable_columns`` 与 ``visible_columns`` 相同，便于兼容旧调用方。
    """

    def __init__(
        self,
        columns: list[str],
        visible_columns: list[str] | None = None,
        editable_columns: list[str] | None = None,
        parent: QWidget | None = None,
        *,
        visible_only: bool = False,
    ) -> None:
        super().__init__(parent)
        self.setWindowTitle("列配置")
        self.setMinimumSize(520, 420)
        self._columns = columns
        self._visible_only = visible_only
        self._visible = set(visible_columns) if visible_columns else set(columns)
        self._editable = set(editable_columns) if editable_columns else None
        self._result_visible: list[str] = []
        self._result_editable: list[str] = []
        self._setup_ui()

    def _setup_ui(self) -> None:
        layout = QVBoxLayout(self)

        self._search = QLineEdit()
        self._search.setPlaceholderText("搜索列名…")
        self._search.setClearButtonEnabled(True)
        self._search.textChanged.connect(self._filter_rows)
        layout.addWidget(self._search)

        ncols = 2 if self._visible_only else 3
        labels = ["列名", "可显示"] if self._visible_only else ["列名", "可显示", "可编辑"]
        self._table = QTableWidget(len(self._columns), ncols)
        self._table.setHorizontalHeaderLabels(labels)
        self._table.horizontalHeader().setSectionResizeMode(0, QHeaderView.ResizeMode.Stretch)
        for column in range(1, ncols):
            self._table.horizontalHeader().setSectionResizeMode(column, QHeaderView.ResizeMode.Fixed)
            self._table.setColumnWidth(column, 84)

        for i, col_name in enumerate(self._columns):
            name_item = QTableWidgetItem(col_name)
            name_item.setFlags(name_item.flags() & ~Qt.ItemFlag.ItemIsEditable)
            self._table.setItem(i, 0, name_item)

            self._table.setCellWidget(i, 1, self._create_checkbox_widget(col_name in self._visible))
            if not self._visible_only:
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

    def _accept(self) -> None:
        self._result_visible = []
        self._result_editable = []
        for i, col_name in enumerate(self._columns):
            visible_check = self._checkbox_at(i, 1)
            if visible_check and visible_check.isChecked():
                self._result_visible.append(col_name)
            if not self._visible_only:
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
        layout = QHBoxLayout(widget)
        layout.addWidget(check)
        layout.setAlignment(Qt.AlignmentFlag.AlignCenter)
        layout.setContentsMargins(0, 0, 0, 0)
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


__all__ = ["ColumnConfigDialog"]
