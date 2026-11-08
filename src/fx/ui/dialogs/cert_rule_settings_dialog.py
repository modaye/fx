"""全局「证件有效期规则」设置对话框。

规则是数据驱动的（见 :mod:`fx_certscan.rules`），因此界面只需提供
「表格编辑 + JSON 导入导出」，无需为每种证件写死表单。
"""

from __future__ import annotations

import json
from pathlib import Path

from PySide6.QtCore import Qt
from PySide6.QtWidgets import (
    QAbstractItemView,
    QComboBox,
    QDialog,
    QDialogButtonBox,
    QFileDialog,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QMessageBox,
    QPushButton,
    QSpinBox,
    QTableWidget,
    QTableWidgetItem,
    QVBoxLayout,
    QWidget,
)
from loguru import logger

from fx_certscan.rules import (
    DEFAULT_WARN_DAYS,
    MatchMode,
    RuleSet,
    Strategy,
    ValidityRule,
    default_rules,
    load_rules,
    save_rules,
)

__all__ = ["CertRuleSettingsDialog", "load_cert_rules", "rules_file_path"]

_RULE_FILE_NAME = "cert_scan_rules.json"

_MATCH_MODE_LABELS: dict[MatchMode, str] = {
    MatchMode.CONTAINS: "包含字符",
    MatchMode.ANY_OF: "包含任一（用 | 分隔）",
    MatchMode.ALL_OF: "全部包含（用 | 分隔）",
    MatchMode.REGEX: "正则表达式",
}

_STRATEGY_LABELS: dict[Strategy, str] = {
    Strategy.EXTRACT_DATE: "识别证件上的有效期",
    Strategy.PERMANENT: "永久有效（忽略纸面日期）",
    Strategy.OFFSET_FROM_ISSUE: "发证日 + 若干年",
    Strategy.OFFSET_FROM_TODAY: "今天 + 若干天（忽略纸面日期）",
}

_COLUMNS: tuple[str, ...] = (
    "启用",
    "规则名称",
    "匹配方式",
    "匹配字符",
    "有效期策略",
    "年",
    "天",
    "临期天数",
    "优先级",
    "说明",
)


class CertRuleSettingsDialog(QDialog):
    """编辑全局证件有效期规则。"""

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setWindowTitle("证件有效期规则设置")
        self.setMinimumSize(1040, 560)

        root = QVBoxLayout(self)
        hint = QLabel(
            "按「优先级」从高到低逐条匹配证件识别文本，命中即停止。\n"
            "「永久有效」与「今天 + N 天」会忽略证件上印的日期；"
            "未命中任何规则时，默认取证件上识别到的有效期（多个日期取最接近到期的）。",
            self,
        )
        hint.setWordWrap(True)
        hint.setProperty("secondary", True)
        root.addWidget(hint)

        self._table = QTableWidget(0, len(_COLUMNS), self)
        self._table.setHorizontalHeaderLabels(list(_COLUMNS))
        self._table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self._table.setSelectionMode(QAbstractItemView.SelectionMode.SingleSelection)
        header = self._table.horizontalHeader()
        header.setSectionResizeMode(QHeaderView.ResizeMode.ResizeToContents)
        header.setSectionResizeMode(3, QHeaderView.ResizeMode.Stretch)
        header.setSectionResizeMode(9, QHeaderView.ResizeMode.Stretch)
        root.addWidget(self._table, stretch=1)

        root.addLayout(self._build_buttons())

        buttons = QDialogButtonBox(
            QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel,
            self,
        )
        buttons.accepted.connect(self._accept)
        buttons.rejected.connect(self.reject)
        root.addWidget(buttons)

        self._load(load_rules(rules_file_path()))

    # -- 构建 -------------------------------------------------------------- #

    def _build_buttons(self) -> QHBoxLayout:
        row = QHBoxLayout()

        add = QPushButton("新增规则", self)
        add.clicked.connect(lambda: self._append_rule(_blank_rule()))
        row.addWidget(add)

        remove = QPushButton("删除选中", self)
        remove.clicked.connect(self._remove_selected)
        row.addWidget(remove)

        reset = QPushButton("恢复默认", self)
        reset.clicked.connect(self._reset_defaults)
        row.addWidget(reset)

        row.addStretch()

        self._warn_days = QSpinBox(self)
        self._warn_days.setRange(0, 3650)
        self._warn_days.setSuffix(" 天内提醒")
        self._warn_days.setValue(DEFAULT_WARN_DAYS)
        row.addWidget(QLabel("全局临期提醒：", self))
        row.addWidget(self._warn_days)

        import_btn = QPushButton("导入…", self)
        import_btn.clicked.connect(self._import_json)
        row.addWidget(import_btn)

        export_btn = QPushButton("导出…", self)
        export_btn.clicked.connect(self._export_json)
        row.addWidget(export_btn)
        return row

    # -- 加载 / 保存 ------------------------------------------------------- #

    def _load(self, rule_set: RuleSet) -> None:
        self._warn_days.setValue(max(0, int(rule_set.default_warn_days)))
        self._table.setRowCount(0)
        for rule in rule_set.rules:
            self._append_rule(rule)

    def _collect(self) -> RuleSet:
        rules = [self._rule_at(row) for row in range(self._table.rowCount())]
        return RuleSet(rules=rules, default_warn_days=int(self._warn_days.value()))

    def _rule_at(self, row: int) -> ValidityRule:
        """把表格一行还原成规则对象。"""
        enabled_item = self._table.item(row, 0)
        mode_box: QComboBox = self._table.cellWidget(row, 2)  # type: ignore[assignment]
        strategy_box: QComboBox = self._table.cellWidget(row, 4)  # type: ignore[assignment]
        years: QSpinBox = self._table.cellWidget(row, 5)  # type: ignore[assignment]
        days: QSpinBox = self._table.cellWidget(row, 6)  # type: ignore[assignment]
        warn: QSpinBox = self._table.cellWidget(row, 7)  # type: ignore[assignment]
        priority: QSpinBox = self._table.cellWidget(row, 8)  # type: ignore[assignment]

        warn_value = int(warn.value())
        return ValidityRule(
            name=_text_of(self._table.item(row, 1)) or "未命名规则",
            match_mode=_coerce(MatchMode, mode_box.currentData(), MatchMode.CONTAINS),
            match_substring=_text_of(self._table.item(row, 3)),
            strategy=_coerce(Strategy, strategy_box.currentData(), Strategy.EXTRACT_DATE),
            offset_years=int(years.value()),
            offset_days=int(days.value()),
            warn_days=None if warn_value < 0 else warn_value,
            priority=int(priority.value()),
            enabled=enabled_item is not None
            and enabled_item.checkState() == Qt.CheckState.Checked,
            note=_text_of(self._table.item(row, 9)),
        )

    def _append_rule(self, rule: ValidityRule) -> None:
        row = self._table.rowCount()
        self._table.insertRow(row)

        check = QTableWidgetItem()
        check.setFlags(
            Qt.ItemFlag.ItemIsUserCheckable
            | Qt.ItemFlag.ItemIsEnabled
            | Qt.ItemFlag.ItemIsSelectable
        )
        check.setCheckState(
            Qt.CheckState.Checked if rule.enabled else Qt.CheckState.Unchecked
        )
        self._table.setItem(row, 0, check)

        self._table.setItem(row, 1, QTableWidgetItem(rule.name))
        self._table.setCellWidget(row, 2, _combo(_MATCH_MODE_LABELS, rule.match_mode))
        self._table.setItem(row, 3, QTableWidgetItem(rule.match_substring))
        self._table.setCellWidget(row, 4, _combo(_STRATEGY_LABELS, rule.strategy))

        years = QSpinBox()
        years.setRange(0, 100)
        years.setValue(max(0, rule.offset_years))
        self._table.setCellWidget(row, 5, years)

        days = QSpinBox()
        days.setRange(0, 36500)
        days.setValue(max(0, rule.offset_days))
        self._table.setCellWidget(row, 6, days)

        warn = QSpinBox()
        warn.setRange(-1, 3650)
        warn.setSpecialValueText("默认")
        warn.setValue(-1 if rule.warn_days is None else rule.warn_days)
        self._table.setCellWidget(row, 7, warn)

        priority = QSpinBox()
        priority.setRange(-999, 999)
        priority.setValue(rule.priority)
        self._table.setCellWidget(row, 8, priority)

        self._table.setItem(row, 9, QTableWidgetItem(rule.note))

    # -- 操作 -------------------------------------------------------------- #

    def _remove_selected(self) -> None:
        row = self._table.currentRow()
        if row < 0:
            QMessageBox.information(self, "删除规则", "请先选中要删除的规则。")
            return
        self._table.removeRow(row)

    def _reset_defaults(self) -> None:
        answer = QMessageBox.question(
            self, "恢复默认", "将丢弃当前所有规则并恢复为内置默认规则，确定继续？"
        )
        if answer != QMessageBox.StandardButton.Yes:
            return
        self._load(default_rules())

    def _import_json(self) -> None:
        path, _ = QFileDialog.getOpenFileName(
            self, "导入规则", str(Path.home()), "JSON 文件 (*.json)"
        )
        if not path:
            return
        try:
            rule_set = RuleSet.from_json(Path(path).read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError) as exc:
            logger.warning("导入规则失败: {} ({})", path, exc)
            QMessageBox.warning(self, "导入失败", f"文件格式不正确：\n{exc}")
            return
        self._load(rule_set)

    def _export_json(self) -> None:
        path, _ = QFileDialog.getSaveFileName(
            self,
            "导出规则",
            str(Path.home() / _RULE_FILE_NAME),
            "JSON 文件 (*.json)",
        )
        if not path:
            return
        try:
            Path(path).write_text(self._collect().to_json() + "\n", encoding="utf-8")
        except OSError as exc:
            QMessageBox.warning(self, "导出失败", str(exc))
            return
        QMessageBox.information(self, "导出完成", f"规则已导出到：\n{path}")

    def _accept(self) -> None:
        rule_set = self._collect()
        invalid = [
            r.name
            for r in rule_set.rules
            if r.enabled
            and r.strategy is not Strategy.EXTRACT_DATE
            and not r.match_substring.strip()
        ]
        if invalid:
            QMessageBox.warning(
                self,
                "规则不完整",
                "下列规则未填写「匹配字符」，会导致该规则匹配全部证件：\n\n"
                + "\n".join(f"　· {name}" for name in invalid),
            )
            return
        try:
            save_rules(rules_file_path(), rule_set)
        except OSError as exc:
            QMessageBox.warning(self, "保存失败", str(exc))
            return
        self.accept()


def rules_file_path() -> Path:
    """规则文件位置：应用数据目录下 ``cert_scan_rules.json``。"""
    from fx.paths import get_app_data_dir

    return get_app_data_dir() / _RULE_FILE_NAME


def load_cert_rules() -> RuleSet:
    """
    读取当前生效的证件有效期规则。

    文件不存在或损坏时退回内置默认规则（:func:`fx_certscan.rules.default_rules`），
    保证扫描功能始终可用。
    """
    return load_rules(rules_file_path())


def _blank_rule() -> ValidityRule:
    return ValidityRule(name="新规则", match_substring="", priority=0)


def _text_of(item: QTableWidgetItem | None) -> str:
    return item.text().strip() if item is not None else ""


def _coerce(enum_cls: type, value, default):  # noqa: ANN001
    """
    把下拉框的取值转成枚举。

    ``QComboBox.addItem(label, key)`` 在 PySide6 中会把枚举降级成它的 value
    字符串，因此这里必须显式转换，否则后续 ``.value`` 访问会崩。
    """
    try:
        return enum_cls(value)
    except (ValueError, TypeError):
        return default


def _combo(labels: dict, current) -> QComboBox:  # noqa: ANN001
    box = QComboBox()
    for key, label in labels.items():
        box.addItem(label, key)
    index = box.findData(current)
    if index >= 0:
        box.setCurrentIndex(index)
    return box
