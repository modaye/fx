"""字段提取规则编辑器：显示名、取值方式和同义词都由用户维护。

嵌在「证件信息提取设置」的第二个页里。规则存 ``cert_field_rules.json``，
抽取时整表替换代码里的内置字段表。
"""

from __future__ import annotations

from pathlib import Path

from PySide6.QtCore import Qt
from PySide6.QtWidgets import (
    QAbstractItemView,
    QComboBox,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QPushButton,
    QTableWidget,
    QTableWidgetItem,
    QVBoxLayout,
    QWidget,
)

from fx_certscan.field_rules import (
    FieldRuleSet,
    builtin_field_rules,
    load_field_rules,
    validate_field_rules,
)
from fx_certscan.fields import FIELD_REGISTRY, FieldKind, FieldSpec

__all__ = [
    "FieldRuleEditor",
    "field_rules_file_path",
    "load_cert_field_rules",
]


_RULE_FILE_NAME = "cert_field_rules.json"

_KIND_LABELS: tuple[tuple[str, FieldKind], ...] = (
    ("文本", FieldKind.TEXT),
    ("身份证号", FieldKind.ID_CARD),
    ("日期", FieldKind.DATE),
    ("日期区间", FieldKind.DATE_RANGE),
    ("期限文字", FieldKind.PERIOD_TEXT),
)


def field_rules_file_path() -> Path:
    """规则文件：应用数据目录下的 ``cert_field_rules.json``。"""
    from fx.paths import get_app_data_dir

    return get_app_data_dir() / _RULE_FILE_NAME


def load_cert_field_rules() -> FieldRuleSet:
    """读取当前生效的字段提取规则；缺失或损坏时用内置默认。"""
    return load_field_rules(field_rules_file_path())


class FieldRuleEditor(QWidget):
    """编辑一份字段提取规则。保存由外层对话框统一做。"""

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 8, 0, 0)

        hint = QLabel(
            "每一行是一个可抽取的字段。扫描时按「显示名」和「同义词」在证件文字里找标签，"
            "再用「取值方式」清洗结果（日期会转成 yyyy-mm-dd，身份证号会校验）。\n"
            "同义词用顿号或逗号分开。勾选「避开限定前缀」后，「使用有效期」不会被当成「有效期」。"
            "内置字段的键不能改，以免已经配好的列对不上；可以改名称、同义词，也可以新增字段。",
            self,
        )
        hint.setWordWrap(True)
        hint.setProperty("secondary", True)
        layout.addWidget(hint)

        self._table = QTableWidget(0, 5, self)
        self._table.setHorizontalHeaderLabels(
            ["字段键", "显示名", "取值方式", "同义词", "避开限定前缀"]
        )
        self._table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        header = self._table.horizontalHeader()
        header.setStretchLastSection(False)
        header.setSectionResizeMode(3, QHeaderView.ResizeMode.Stretch)
        layout.addWidget(self._table, stretch=1)

        buttons = QHBoxLayout()
        add = QPushButton("新增字段", self)
        add.clicked.connect(self._add_row)
        buttons.addWidget(add)
        remove = QPushButton("删除字段", self)
        remove.clicked.connect(self._remove_row)
        buttons.addWidget(remove)
        reset = QPushButton("恢复内置字段", self)
        reset.clicked.connect(self._reset)
        buttons.addWidget(reset)
        buttons.addStretch()
        layout.addLayout(buttons)

    def load_rules(self, rules: FieldRuleSet) -> None:
        """用一份规则重填表格。"""
        self._table.setRowCount(0)
        for spec in rules.fields:
            self._append(spec, key_locked=spec.key in FIELD_REGISTRY)

    def collect(self) -> FieldRuleSet:
        """读出表格当前内容。空行会被丢掉。"""
        fields: list[FieldSpec] = []
        for row in range(self._table.rowCount()):
            key_item = self._table.item(row, 0)
            label_item = self._table.item(row, 1)
            synonym_item = self._table.item(row, 3)
            prefix_item = self._table.item(row, 4)
            box: QComboBox | None = self._table.cellWidget(row, 2)  # type: ignore[assignment]
            key = (key_item.text().strip() if key_item is not None else "")
            label = (label_item.text().strip() if label_item is not None else "")
            if not key and not label:
                continue
            kind = FieldKind.TEXT
            if box is not None and box.currentData():
                try:
                    kind = FieldKind(str(box.currentData()))
                except ValueError:
                    kind = FieldKind.TEXT
            synonyms = _split_synonyms(
                synonym_item.text() if synonym_item is not None else "",
                label,
            )
            reject = True
            if prefix_item is not None:
                reject = prefix_item.checkState() == Qt.CheckState.Checked
            fields.append(
                FieldSpec(
                    key=key,
                    label=label or key,
                    kind=kind,
                    synonyms=synonyms,
                    reject_prefixed=reject,
                )
            )
        return FieldRuleSet(fields=fields)

    def problems(self) -> list[str]:
        """当前表格里过不了保存的问题。"""
        return validate_field_rules(self.collect())

    def _append(self, spec: FieldSpec, *, key_locked: bool) -> None:
        row = self._table.rowCount()
        self._table.insertRow(row)

        key_item = QTableWidgetItem(spec.key)
        if key_locked:
            key_item.setFlags(key_item.flags() & ~Qt.ItemFlag.ItemIsEditable)
            key_item.setToolTip("内置字段的键不能修改")
        self._table.setItem(row, 0, key_item)
        self._table.setItem(row, 1, QTableWidgetItem(spec.label))

        box = QComboBox(self._table)
        for caption, kind in _KIND_LABELS:
            box.addItem(caption, kind.value)
        index = box.findData(spec.kind.value)
        box.setCurrentIndex(max(0, index))
        self._table.setCellWidget(row, 2, box)

        self._table.setItem(row, 3, QTableWidgetItem("、".join(spec.synonyms)))

        flag = QTableWidgetItem()
        flag.setFlags(
            Qt.ItemFlag.ItemIsUserCheckable
            | Qt.ItemFlag.ItemIsEnabled
            | Qt.ItemFlag.ItemIsSelectable
        )
        flag.setCheckState(
            Qt.CheckState.Checked if spec.reject_prefixed else Qt.CheckState.Unchecked
        )
        self._table.setItem(row, 4, flag)

    def _add_row(self) -> None:
        existing = {spec.key for spec in self.collect().fields}
        index = 1
        while f"custom_{index}" in existing:
            index += 1
        self._append(
            FieldSpec(key=f"custom_{index}", label="新字段", kind=FieldKind.TEXT),
            key_locked=False,
        )
        self._table.selectRow(self._table.rowCount() - 1)

    def _remove_row(self) -> None:
        row = self._table.currentRow()
        if row >= 0:
            self._table.removeRow(row)

    def _reset(self) -> None:
        self.load_rules(builtin_field_rules())


def _split_synonyms(text: str, label: str) -> tuple[str, ...]:
    """顿号、逗号都当成分隔符。显示名本身不必再写进同义词。"""
    normalized = text.replace(",", "、").replace("，", "、")
    seen: dict[str, None] = {}
    for part in normalized.split("、"):
        item = part.strip()
        if item and item != label:
            seen.setdefault(item, None)
    return tuple(seen)
