"""全局「生成文档规则」设置：显示名 + 模板列表头正则 + 保存文件名列表头正则。

一条规则同时确定两端：哪一列放模板、哪一列放生成结果的保存文件名。
两端都用正则匹配表头，且都必须唯一命中，右上角才会出现对应生成按钮。
"""

from __future__ import annotations

import re

from PySide6.QtCore import Qt
from PySide6.QtWidgets import (
    QAbstractItemView,
    QDialog,
    QDialogButtonBox,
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

from fx.domain.generation_rules import (
    BUILTIN_OUTPUT_FILENAME_HEADER_PATTERN,
    DocumentGenerationRule,
    new_generation_rule_id,
)
from fx.ui.user_preferences import (
    read_document_generation_rules,
    write_document_generation_rules,
)


class DocumentGenerationSettingsDialog(QDialog):
    """
    配置多条生成规则。

    保存后，当前工作表里一条规则的两列都唯一命中时，才会出现对应的生成按钮。
    同一列里既有 Word 又有 Excel 时分成两个按钮。工具栏最多直接显示 3 个，
    其余放进「更多生成」。
    """

    _COL_LABEL = 0
    _COL_PATTERN = 1
    _COL_FILENAME_PATTERN = 2

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setWindowTitle("生成文档规则")
        self.setMinimumSize(860, 400)

        root = QVBoxLayout(self)
        hint = QLabel(
            "每条规则用两段正则分别匹配表头（先去掉首尾空白）："
            "左边锁定「模板列」，右边锁定「保存文件名列」。"
            "三段都唯一命中时，右上角才出现生成按钮；命中多列或没命中则不显示。"
            "保存列留空时按「保存文件名 / 输出文件名」识别。"
            "显示名留空时，按钮用当前工作表名。"
            "同一列里 Word 与 Excel 各一个按钮。"
            "工具栏最多直接显示 3 个，其余在「更多生成」里。"
        )
        hint.setWordWrap(True)
        root.addWidget(hint)

        self._table = QTableWidget(0, 3)
        self._table.setHorizontalHeaderLabels(
            ["显示名", "模板列表头（正则）", "保存文件名列表头（正则）"],
        )
        header = self._table.horizontalHeader()
        header.setSectionResizeMode(QHeaderView.ResizeMode.Stretch)
        header.setSectionResizeMode(self._COL_LABEL, QHeaderView.ResizeMode.ResizeToContents)
        self._table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self._table.setSelectionMode(QAbstractItemView.SelectionMode.SingleSelection)
        root.addWidget(self._table, 1)

        self._empty_hint = QLabel()
        self._empty_hint.setWordWrap(True)
        self._empty_hint.setStyleSheet("color: #666;")
        self._empty_hint.setText(
            f"保存列留空时的内置正则：{BUILTIN_OUTPUT_FILENAME_HEADER_PATTERN}",
        )
        root.addWidget(self._empty_hint)

        btn_row = QHBoxLayout()
        add_btn = QPushButton("添加规则…")
        add_btn.clicked.connect(self._add_row)
        del_btn = QPushButton("删除选中")
        del_btn.clicked.connect(self._remove_selected)
        btn_row.addWidget(add_btn)
        btn_row.addWidget(del_btn)
        btn_row.addStretch()
        root.addLayout(btn_row)

        for rule in read_document_generation_rules():
            self._append_rule_row(rule)

        buttons = QDialogButtonBox(
            QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel,
        )
        buttons.accepted.connect(self._on_accept)
        buttons.rejected.connect(self.reject)
        root.addWidget(buttons)

    def _append_rule_row(self, rule: DocumentGenerationRule) -> None:
        row = self._table.rowCount()
        self._table.insertRow(row)
        label_item = QTableWidgetItem(rule.label)
        label_item.setData(Qt.ItemDataRole.UserRole, rule.id)
        self._table.setItem(row, self._COL_LABEL, label_item)
        self._table.setItem(row, self._COL_PATTERN, QTableWidgetItem(rule.header_pattern))
        self._table.setItem(
            row,
            self._COL_FILENAME_PATTERN,
            QTableWidgetItem(rule.filename_header_pattern),
        )

    def _add_row(self) -> None:
        self._append_rule_row(
            DocumentGenerationRule(
                id=new_generation_rule_id(),
                label="",
                header_pattern="",
                filename_header_pattern="",
            ),
        )

    def _remove_selected(self) -> None:
        row = self._table.currentRow()
        if row >= 0:
            self._table.removeRow(row)

    def _cell_text(self, row: int, column: int) -> str:
        item = self._table.item(row, column)
        return (item.text() if item is not None else "").strip()

    def _collect_rules(self) -> list[DocumentGenerationRule]:
        rules: list[DocumentGenerationRule] = []
        for row in range(self._table.rowCount()):
            label_item = self._table.item(row, self._COL_LABEL)
            rule_id = ""
            if label_item is not None:
                raw_id = label_item.data(Qt.ItemDataRole.UserRole)
                if raw_id:
                    rule_id = str(raw_id)
            if not rule_id:
                rule_id = new_generation_rule_id()
            rules.append(
                DocumentGenerationRule(
                    id=rule_id,
                    label=self._cell_text(row, self._COL_LABEL),
                    header_pattern=self._cell_text(row, self._COL_PATTERN),
                    filename_header_pattern=self._cell_text(row, self._COL_FILENAME_PATTERN),
                ),
            )
        return rules

    def _validate_rules(self, rules: list[DocumentGenerationRule]) -> str | None:
        """逐条校验必填与正则；返回第一条错误说明，全部通过时返回 ``None``。"""
        for index, rule in enumerate(rules, start=1):
            if not rule.header_pattern:
                return f"第 {index} 行：模板列正则不能为空。"
            try:
                re.compile(rule.header_pattern)
            except re.error as exc:
                return f"第 {index} 行模板列正则无法编译：{exc}"
            if not rule.filename_header_pattern:
                continue
            try:
                re.compile(rule.filename_header_pattern)
            except re.error as exc:
                return f"第 {index} 行保存列正则无法编译：{exc}"
        return None

    def _on_accept(self) -> None:
        rules = self._collect_rules()
        if not rules:
            QMessageBox.warning(self, "规则不完整", "至少保留一条生成规则。")
            return
        error = self._validate_rules(rules)
        if error is not None:
            QMessageBox.warning(self, "规则不完整", error)
            return
        write_document_generation_rules(rules)
        self.accept()


__all__ = ["DocumentGenerationSettingsDialog"]
