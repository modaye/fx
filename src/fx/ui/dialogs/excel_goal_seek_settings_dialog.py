"""全局 Excel 单变量求解（Goal Seek）规则设置。"""

from __future__ import annotations

import re

from PySide6.QtCore import Qt
from PySide6.QtWidgets import (
    QAbstractItemView,
    QDialog,
    QDialogButtonBox,
    QDoubleSpinBox,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QMessageBox,
    QPushButton,
    QTableWidget,
    QTableWidgetItem,
    QVBoxLayout,
    QWidget,
)

from fx.domain.goal_seek import GoalSeekPreset, new_preset_id
from fx.ui.user_preferences import read_goal_seek_presets, write_goal_seek_presets


class ExcelGoalSeekSettingsDialog(QDialog):
    """
    配置多条求解规则：显示名、公式列表头正则、变量列表头正则、目标值。

    保存后，当前工作表的公式列与变量列都能唯一对上表头时，
    Excel 数据表右上角才会出现对应的求解按钮。
    """

    _COL_LABEL = 0
    _COL_GOAL = 1
    _COL_VAR = 2
    _COL_VALUE = 3

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setWindowTitle("Excel 变量求解规则")
        self.setMinimumSize(720, 360)

        root = QVBoxLayout(self)
        hint = QLabel(
            "每条规则用正则匹配工作表表头（含隐藏列）。"
            "公式列与变量列都只匹配到唯一列名时，"
            "Excel 数据表右上角才会出现「显示名(变量)求解」按钮。"
            "对不上的规则不显示按钮。需要 Windows 与本机 Microsoft Excel。"
        )
        hint.setWordWrap(True)
        root.addWidget(hint)

        self._table = QTableWidget(0, 4)
        self._table.setHorizontalHeaderLabels(
            ["显示名", "公式列表头（正则）", "变量列表头（正则）", "目标值"],
        )
        self._table.horizontalHeader().setSectionResizeMode(
            QHeaderView.ResizeMode.Stretch,
        )
        self._table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self._table.setSelectionMode(QAbstractItemView.SelectionMode.SingleSelection)
        root.addWidget(self._table, 1)

        btn_row = QHBoxLayout()
        add_btn = QPushButton("添加规则…")
        add_btn.clicked.connect(self._add_row)
        del_btn = QPushButton("删除选中")
        del_btn.clicked.connect(self._remove_selected)
        btn_row.addWidget(add_btn)
        btn_row.addWidget(del_btn)
        btn_row.addStretch()
        root.addLayout(btn_row)

        for preset in read_goal_seek_presets():
            self._append_preset_row(preset)

        buttons = QDialogButtonBox(
            QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel,
        )
        buttons.accepted.connect(self._on_accept)
        buttons.rejected.connect(self.reject)
        root.addWidget(buttons)

    def _append_preset_row(self, preset: GoalSeekPreset) -> None:
        row = self._table.rowCount()
        self._table.insertRow(row)
        label_item = QTableWidgetItem(preset.label)
        label_item.setData(Qt.ItemDataRole.UserRole, preset.id)
        self._table.setItem(row, self._COL_LABEL, label_item)
        self._table.setItem(row, self._COL_GOAL, QTableWidgetItem(preset.goal_header_pattern))
        self._table.setItem(row, self._COL_VAR, QTableWidgetItem(preset.var_header_pattern))
        spin = QDoubleSpinBox()
        spin.setRange(-1e12, 1e12)
        spin.setDecimals(6)
        spin.setValue(float(preset.goal_value))
        self._table.setCellWidget(row, self._COL_VALUE, spin)

    def _add_row(self) -> None:
        self._append_preset_row(
            GoalSeekPreset(
                id=new_preset_id(),
                label="",
                goal_header_pattern="",
                var_header_pattern="",
                goal_value=0.0,
            ),
        )

    def _remove_selected(self) -> None:
        row = self._table.currentRow()
        if row >= 0:
            self._table.removeRow(row)

    def _collect_presets(self) -> list[GoalSeekPreset]:
        presets: list[GoalSeekPreset] = []
        for row in range(self._table.rowCount()):
            label_item = self._table.item(row, self._COL_LABEL)
            goal_item = self._table.item(row, self._COL_GOAL)
            var_item = self._table.item(row, self._COL_VAR)
            label = (label_item.text() if label_item else "").strip()
            goal_pat = (goal_item.text() if goal_item else "").strip()
            var_pat = (var_item.text() if var_item else "").strip()
            label_item = self._table.item(row, self._COL_LABEL)
            pid = ""
            if label_item is not None:
                raw_id = label_item.data(Qt.ItemDataRole.UserRole)
                if raw_id:
                    pid = str(raw_id)
            if not pid:
                pid = new_preset_id()
            spin = self._table.cellWidget(row, self._COL_VALUE)
            goal_value = 0.0
            if isinstance(spin, QDoubleSpinBox):
                goal_value = float(spin.value())
            presets.append(
                GoalSeekPreset(
                    id=pid,
                    label=label,
                    goal_header_pattern=goal_pat,
                    var_header_pattern=var_pat,
                    goal_value=goal_value,
                ),
            )
        return presets

    def _on_accept(self) -> None:
        presets = self._collect_presets()
        for i, p in enumerate(presets, start=1):
            if not p.goal_header_pattern or not p.var_header_pattern:
                QMessageBox.warning(
                    self,
                    "规则不完整",
                    f"第 {i} 行：公式列与变量列正则均不能为空。",
                )
                return
            try:
                re.compile(p.goal_header_pattern)
                re.compile(p.var_header_pattern)
            except re.error as e:
                QMessageBox.warning(
                    self,
                    "正则无效",
                    f"第 {i} 行正则无法编译：{e}",
                )
                return
        write_goal_seek_presets(presets)
        self.accept()


__all__ = ["ExcelGoalSeekSettingsDialog"]
