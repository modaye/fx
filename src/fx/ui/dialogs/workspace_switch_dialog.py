"""切换工作空间对话框：搜索名称，按最近打开时间排列。"""

from __future__ import annotations

from collections.abc import Sequence

from PySide6.QtCore import Qt
from PySide6.QtWidgets import (
    QDialog,
    QDialogButtonBox,
    QHeaderView,
    QLabel,
    QLineEdit,
    QTableWidget,
    QTableWidgetItem,
    QVBoxLayout,
    QWidget,
)

from fx.domain.dtos import WorkspaceSummaryDTO
from fx.ui.workspace_switch_list import WorkspaceSwitchList

__all__ = ["WorkspaceSwitchDialog"]

_NAME_COLUMN = 0
_ACTIVITY_COLUMN = 1
_ID_ROLE = Qt.ItemDataRole.UserRole
_DIALOG_MARGIN = 16
_DIALOG_SPACING = 12


class WorkspaceSwitchDialog(QDialog):
    """从已注册工作空间中选一个打开。

    只显示名称和最近操作时间。内部 id 存在行数据里，不出现在单元格文字中。
    """

    def __init__(
        self,
        items: Sequence[WorkspaceSummaryDTO],
        *,
        current_id: str | None,
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self.setWindowTitle("切换工作空间")
        self.setMinimumSize(520, 420)
        self._catalog = WorkspaceSwitchList(items)
        self._current_id = current_id

        layout = QVBoxLayout(self)
        layout.setContentsMargins(_DIALOG_MARGIN, _DIALOG_MARGIN, _DIALOG_MARGIN, _DIALOG_MARGIN)
        layout.setSpacing(_DIALOG_SPACING)

        self._search = QLineEdit(self)
        self._search.setPlaceholderText("搜索工作空间")
        self._search.setClearButtonEnabled(True)
        self._search.textChanged.connect(self._refill)
        self._search.returnPressed.connect(self._accept_current)
        layout.addWidget(self._search)

        self._table = QTableWidget(0, 2, self)
        self._table.setHorizontalHeaderLabels(["名称", "最近操作"])
        self._table.verticalHeader().setVisible(False)
        self._table.setSelectionBehavior(QTableWidget.SelectionBehavior.SelectRows)
        self._table.setSelectionMode(QTableWidget.SelectionMode.SingleSelection)
        self._table.setEditTriggers(QTableWidget.EditTrigger.NoEditTriggers)
        self._table.setShowGrid(False)
        self._table.setAlternatingRowColors(True)
        header = self._table.horizontalHeader()
        header.setSectionResizeMode(_NAME_COLUMN, QHeaderView.ResizeMode.Stretch)
        header.setSectionResizeMode(_ACTIVITY_COLUMN, QHeaderView.ResizeMode.ResizeToContents)
        header.setStretchLastSection(False)
        self._table.cellDoubleClicked.connect(lambda *_args: self._accept_current())
        layout.addWidget(self._table, 1)

        self._empty = QLabel("没有匹配的工作空间", self)
        self._empty.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self._empty.hide()
        layout.addWidget(self._empty)

        self._buttons = QDialogButtonBox(
            QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel,
            self,
        )
        self._buttons.accepted.connect(self._accept_current)
        self._buttons.rejected.connect(self.reject)
        layout.addWidget(self._buttons)

        self._refill("")
        self._search.setFocus()

    def selected_workspace_id(self) -> str | None:
        """当前选中行的工作空间 id；没有选中时返回 ``None``。"""
        row = self._table.currentRow()
        if row < 0:
            return None
        item = self._table.item(row, _NAME_COLUMN)
        if item is None:
            return None
        value = item.data(_ID_ROLE)
        return value if isinstance(value, str) and value else None

    def listed_ids(self) -> list[str]:
        """当前表格中的工作空间 id，供测试核对顺序与搜索结果。"""
        found: list[str] = []
        for row in range(self._table.rowCount()):
            item = self._table.item(row, _NAME_COLUMN)
            if item is None:
                continue
            value = item.data(_ID_ROLE)
            if isinstance(value, str):
                found.append(value)
        return found

    def listed_name_texts(self) -> list[str]:
        """名称列的可见文字。"""
        texts: list[str] = []
        for row in range(self._table.rowCount()):
            item = self._table.item(row, _NAME_COLUMN)
            texts.append("" if item is None else item.text())
        return texts

    def set_query(self, query: str) -> None:
        """设置搜索词并立即刷新列表。"""
        self._search.setText(query)

    def _accept_current(self) -> None:
        if self.selected_workspace_id() is None:
            return
        self.accept()

    def _refill(self, query: str) -> None:
        previous = self.selected_workspace_id()
        rows = self._catalog.filtered(query)
        self._table.setRowCount(len(rows))
        preferred = previous if previous is not None else self._current_id
        select_row = 0 if rows else -1
        for index, item in enumerate(rows):
            name = QTableWidgetItem(self._catalog.name_text(item, current=item.id == self._current_id))
            name.setData(_ID_ROLE, item.id)
            name.setFlags(name.flags() & ~Qt.ItemFlag.ItemIsEditable)
            when = QTableWidgetItem(self._catalog.activity_text(item))
            when.setFlags(when.flags() & ~Qt.ItemFlag.ItemIsEditable)
            self._table.setItem(index, _NAME_COLUMN, name)
            self._table.setItem(index, _ACTIVITY_COLUMN, when)
            if item.id == preferred:
                select_row = index
        self._empty.setVisible(not rows)
        self._table.setVisible(bool(rows))
        ok_button = self._buttons.button(QDialogButtonBox.StandardButton.Ok)
        if ok_button is not None:
            ok_button.setEnabled(bool(rows))
        if select_row >= 0:
            self._table.selectRow(select_row)
