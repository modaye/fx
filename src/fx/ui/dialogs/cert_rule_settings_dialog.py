"""全局「证件有效期规则」设置对话框。

规则是数据驱动的（见 :mod:`fx_certscan.rules`），因此界面只需提供
「表格编辑 + JSON 导入导出」，无需为每种证件写死表单。
"""

from __future__ import annotations

import json
from pathlib import Path

from fx_certscan.payments import (
    DEFAULT_INCLUDE_CURRENT_MONTH,
    MAX_REQUIRED_MONTHS,
    PaymentBase,
)
from fx_certscan.rule_excel import (
    INCLUDE_CURRENT_KEYS,
    INCLUDE_CURRENT_LABELS,
    MATCH_MODE_LABELS,
    PAYMENT_BASE_LABELS,
    STRATEGY_LABELS,
    RuleExcelError,
    include_current_from_key,
    read_rule_set,
    write_rule_set,
)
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
from loguru import logger
from PySide6.QtCore import Qt
from PySide6.QtWidgets import (
    QAbstractItemView,
    QCheckBox,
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

from fx.ui.user_preferences import (
    read_cert_scan_include_docx_images,
    write_cert_scan_include_docx_images,
)

__all__ = ["CertRuleSettingsDialog", "load_cert_rules", "rules_file_path"]

_RULE_FILE_NAME = "cert_scan_rules.json"
"""生效中的规则文件（JSON 是内部存储格式，用户不必直接编辑它）。"""

_RULE_EXPORT_FILE_NAME = "cert_scan_rules.xlsx"
"""「导出…」对话框里的默认文件名。"""


# 两个轴各自单选：基准月用今天还是打印日、当月算不算进窗口，互不干扰。
_INCLUDE_CURRENT_LABELS: dict[str, str] = {
    INCLUDE_CURRENT_KEYS[False]: INCLUDE_CURRENT_LABELS[False],
    INCLUDE_CURRENT_KEYS[True]: INCLUDE_CURRENT_LABELS[True],
}

_PAYMENT_BASE_TIP = (
    "只对「近 N 个月有缴费记录」生效。\n"
    "「扫描当天」= 从扫描当天的月份往前数；"
    "「打印/开具月」= 从证明上打印时间所在月往前数，没有该日期时退回扫描当天。"
)

_INCLUDE_CURRENT_TIP = (
    "只对「近 N 个月有缴费记录」生效。\n"
    "默认「不包含本月」：当月社保通常尚未入账，把当月算进窗口会把正常证明判成缺缴。\n"
    "确实要求覆盖到当月时，改成「包含本月」。"
)

_COLUMNS: tuple[str, ...] = (
    "启用",
    "规则名称",
    "匹配方式",
    "匹配字符",
    "有效期策略",
    "年",
    "天",
    "近几月",
    "基准月",
    "包含本月",
    "临期天数",
    "说明",
)


class _Col:
    """表格列下标（0 基）。集中定义，避免插列后各处魔法数字错位。"""

    ENABLED = 0
    NAME = 1
    MATCH_MODE = 2
    MATCH_TEXT = 3
    STRATEGY = 4
    YEARS = 5
    DAYS = 6
    MONTHS = 7
    PAYMENT_BASE = 8
    INCLUDE_CURRENT = 9
    WARN_DAYS = 10
    NOTE = 11


class CertRuleSettingsDialog(QDialog):
    """编辑全局证件有效期规则。"""

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setWindowTitle("证件有效期规则设置")
        self.setMinimumSize(1280, 600)

        root = QVBoxLayout(self)
        hint = QLabel(
            "按表格从上到下逐条匹配证件识别文本，命中即停止。\n"
            "参保证明会先看纸面上的有效期（验证码、查询码上的日期不算），"
            "已过期则直接判过期；否则按「近几月 + 基准月 + 是否包含本月」核对缴费。"
            "读不出月份时标为待核对。\n"
            "「基准月」与「包含本月」是两个独立的轴，各选一个：基准用今天还是打印日、"
            "当月算不算进窗口。默认「扫描当天 + 不包含本月」——当月社保通常还没入账，"
            "算进去会把正常证明判成缺缴。\n"
            "未命中任何规则时，取证件上最接近到期的日期。",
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
        header.setSectionResizeMode(_Col.MATCH_TEXT, QHeaderView.ResizeMode.Stretch)
        header.setSectionResizeMode(_Col.NOTE, QHeaderView.ResizeMode.Stretch)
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

        self._include_docx = QCheckBox("同时检查 Word 文档（正文、表格和插入的图片）", self)
        self._include_docx.setToolTip(
            "勾选后，.docx / .docm 按整份判定：正文、缴费月份表格和插入的图片"
            "合并成一条结论。确定后记住这个选项。"
        )
        self._include_docx.setChecked(read_cert_scan_include_docx_images())
        row.addWidget(self._include_docx)

        row.addStretch()

        self._warn_days = QSpinBox(self)
        self._warn_days.setRange(0, 3650)
        self._warn_days.setSuffix(" 天内提醒")
        self._warn_days.setValue(DEFAULT_WARN_DAYS)
        row.addWidget(QLabel("全局临期提醒：", self))
        row.addWidget(self._warn_days)

        import_btn = QPushButton("导入…", self)
        import_btn.setToolTip("从 Excel 工作簿导入规则（也支持旧的 JSON 文件）")
        import_btn.clicked.connect(self._import_rules)
        row.addWidget(import_btn)

        export_btn = QPushButton("导出…", self)
        export_btn.setToolTip("导出为 Excel 工作簿，可直接在表格里修改后再导入")
        export_btn.clicked.connect(self._export_rules)
        row.addWidget(export_btn)
        return row

    # -- 加载 / 保存 ------------------------------------------------------- #

    def _load(self, rule_set: RuleSet) -> None:
        self._warn_days.setValue(max(0, int(rule_set.default_warn_days)))
        self._table.setRowCount(0)
        # 旧配置里的优先级只决定打开时的上下顺序，界面不再单独显示这个数字。
        ordered = sorted(rule_set.rules, key=lambda rule: -rule.priority)
        for rule in ordered:
            self._append_rule(rule)

    def _collect(self) -> RuleSet:
        rules = [self._rule_at(row) for row in range(self._table.rowCount())]
        return RuleSet(rules=rules, default_warn_days=int(self._warn_days.value()))

    def _rule_at(self, row: int) -> ValidityRule:
        """把表格一行还原成规则对象。"""
        enabled_item = self._table.item(row, _Col.ENABLED)
        mode_box: QComboBox = self._table.cellWidget(row, _Col.MATCH_MODE)  # type: ignore[assignment]
        strategy_box: QComboBox = self._table.cellWidget(row, _Col.STRATEGY)  # type: ignore[assignment]
        years: QSpinBox = self._table.cellWidget(row, _Col.YEARS)  # type: ignore[assignment]
        days: QSpinBox = self._table.cellWidget(row, _Col.DAYS)  # type: ignore[assignment]
        months: QSpinBox = self._table.cellWidget(row, _Col.MONTHS)  # type: ignore[assignment]
        base_box: QComboBox = self._table.cellWidget(row, _Col.PAYMENT_BASE)  # type: ignore[assignment]
        current_box: QComboBox = self._table.cellWidget(row, _Col.INCLUDE_CURRENT)  # type: ignore[assignment]
        warn: QSpinBox = self._table.cellWidget(row, _Col.WARN_DAYS)  # type: ignore[assignment]

        warn_value = int(warn.value())
        # 上面的规则先匹配。数字只写给求值器，界面不再让用户填优先级。
        priority = (self._table.rowCount() - row) * 10
        return ValidityRule(
            name=_text_of(self._table.item(row, _Col.NAME)) or "未命名规则",
            match_mode=_coerce(MatchMode, mode_box.currentData(), MatchMode.CONTAINS),
            match_substring=_text_of(self._table.item(row, _Col.MATCH_TEXT)),
            strategy=_coerce(Strategy, strategy_box.currentData(), Strategy.EXTRACT_DATE),
            offset_years=int(years.value()),
            offset_days=int(days.value()),
            required_months=int(months.value()),
            payment_base=_coerce(PaymentBase, base_box.currentData(), PaymentBase.TODAY),
            include_current_month=include_current_from_key(
                current_box.currentData(), DEFAULT_INCLUDE_CURRENT_MONTH
            ),
            warn_days=None if warn_value < 0 else warn_value,
            priority=priority,
            enabled=enabled_item is not None
            and enabled_item.checkState() == Qt.CheckState.Checked,
            note=_text_of(self._table.item(row, _Col.NOTE)),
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
        self._table.setItem(row, _Col.ENABLED, check)

        self._table.setItem(row, _Col.NAME, QTableWidgetItem(rule.name))
        self._table.setCellWidget(
            row, _Col.MATCH_MODE, _combo(MATCH_MODE_LABELS, rule.match_mode)
        )
        self._table.setItem(row, _Col.MATCH_TEXT, QTableWidgetItem(rule.match_substring))
        self._table.setCellWidget(
            row, _Col.STRATEGY, _combo(STRATEGY_LABELS, rule.strategy)
        )

        years = QSpinBox()
        years.setRange(0, 100)
        years.setValue(max(0, rule.offset_years))
        self._table.setCellWidget(row, _Col.YEARS, years)

        days = QSpinBox()
        days.setRange(0, 36500)
        days.setValue(max(0, rule.offset_days))
        self._table.setCellWidget(row, _Col.DAYS, days)

        months = QSpinBox()
        months.setRange(1, MAX_REQUIRED_MONTHS)
        months.setSuffix(" 个月")
        months.setToolTip("「近 N 个月有缴费记录」策略要求覆盖的月数")
        months.setValue(max(1, rule.required_months))
        self._table.setCellWidget(row, _Col.MONTHS, months)

        base_box = _combo(PAYMENT_BASE_LABELS, rule.payment_base)
        base_box.setToolTip(_PAYMENT_BASE_TIP)
        self._table.setCellWidget(row, _Col.PAYMENT_BASE, base_box)

        current_box = _combo(
            _INCLUDE_CURRENT_LABELS,
            INCLUDE_CURRENT_KEYS[bool(rule.include_current_month)],
        )
        current_box.setToolTip(_INCLUDE_CURRENT_TIP)
        self._table.setCellWidget(row, _Col.INCLUDE_CURRENT, current_box)

        warn = QSpinBox()
        warn.setRange(-1, 3650)
        warn.setSpecialValueText("默认")
        warn.setValue(-1 if rule.warn_days is None else rule.warn_days)
        self._table.setCellWidget(row, _Col.WARN_DAYS, warn)

        self._table.setItem(row, _Col.NOTE, QTableWidgetItem(rule.note))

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

    def _import_rules(self) -> None:
        """
        从文件导入规则。

        Excel 是主格式（一行一条规则，可直接改）；JSON 仅保留给历史文件，
        避免用户手里已有的导出文件突然读不了。
        """
        path, _ = QFileDialog.getOpenFileName(
            self,
            "导入规则",
            str(Path.home()),
            "Excel 工作簿 (*.xlsx);;JSON 文件 (*.json)",
        )
        if not path:
            return
        source = Path(path)
        try:
            if source.suffix.lower() == ".json":
                rule_set = RuleSet.from_json(source.read_text(encoding="utf-8"))
                issues: tuple[str, ...] = ()
            else:
                result = read_rule_set(source)
                rule_set, issues = result.rule_set, result.issues
        except (OSError, json.JSONDecodeError, RuleExcelError) as exc:
            logger.warning("导入规则失败: {} ({})", path, exc)
            QMessageBox.warning(self, "导入失败", f"文件格式不正确：\n{exc}")
            return

        if not rule_set.rules:
            QMessageBox.information(
                self, "导入规则", "文件里没有任何规则，已保留当前设置。"
            )
            return
        self._load(rule_set)
        if issues:
            self._report_import_issues(issues)

    def _report_import_issues(self, issues: tuple[str, ...]) -> None:
        """把导入时的瑕疵一次性告诉用户，不逐条弹窗打断。"""
        detail = "\n".join(f"　· {item}" for item in issues)
        QMessageBox.information(
            self,
            "导入完成（有提示）",
            "规则已导入，但有以下情况需要留意：\n\n" + detail,
        )

    def _export_rules(self) -> None:
        """把当前表格内容导出为 Excel（一行一条规则，枚举带下拉）。"""
        path, _ = QFileDialog.getSaveFileName(
            self,
            "导出规则",
            str(Path.home() / _RULE_EXPORT_FILE_NAME),
            "Excel 工作簿 (*.xlsx)",
        )
        if not path:
            return
        target = Path(path)
        if target.suffix.lower() != ".xlsx":
            # 用户可能手打了别的后缀；静默补全成 xlsx，避免导出成 Excel 打不开的文件
            target = target.with_suffix(".xlsx")
        try:
            write_rule_set(self._collect(), target)
        except OSError as exc:
            QMessageBox.warning(self, "导出失败", str(exc))
            return
        QMessageBox.information(
            self,
            "导出完成",
            f"规则已导出到：\n{target}\n\n"
            "可以直接在 Excel 里增删改；「启用」「匹配方式」「有效期策略」"
            "「基准月」「包含本月」列带下拉选项。改完用「导入…」读回来。",
        )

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
        write_cert_scan_include_docx_images(self._include_docx.isChecked())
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
    return ValidityRule(name="新规则", match_substring="")


def _text_of(item: QTableWidgetItem | None) -> str:
    return item.text().strip() if item is not None else ""


def _coerce(enum_cls: type, value, default):
    """
    把下拉框的取值转成枚举。

    ``QComboBox.addItem(label, key)`` 在 PySide6 中会把枚举降级成它的 value
    字符串，因此这里必须显式转换，否则后续 ``.value`` 访问会崩。
    """
    try:
        return enum_cls(value)
    except (ValueError, TypeError):
        return default


def _combo(labels: dict, current) -> QComboBox:
    box = QComboBox()
    for key, label in labels.items():
        box.addItem(label, key)
    index = box.findData(current)
    if index >= 0:
        box.setCurrentIndex(index)
    return box
