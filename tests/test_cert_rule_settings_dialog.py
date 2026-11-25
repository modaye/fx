"""证件规则设置对话框：加载、收集与校验逻辑。"""

from __future__ import annotations

from pathlib import Path
from unittest.mock import patch

import pytest
from fx_certscan.payments import PaymentBase
from fx_certscan.rules import MatchMode, RuleSet, Strategy, ValidityRule
from PySide6.QtWidgets import QApplication

from fx.ui.dialogs import cert_rule_settings_dialog as dlg_mod
from fx.ui.dialogs import validity_rules_editor as editor_mod


@pytest.fixture(autouse=True)
def _isolate_rules_file(tmp_path: Path):
    """把规则文件重定向到临时目录，避免污染真实配置。"""
    rules_path = tmp_path / "cert_scan_rules.json"
    with patch.object(dlg_mod, "rules_file_path", return_value=rules_path):
        yield rules_path


@pytest.fixture(autouse=True)
def _isolate_docx_preference():
    """打开对话框和点确定都不要改到本机「同时检查 Word」设置。"""
    with (
        patch.object(dlg_mod, "read_cert_scan_include_docx_images", return_value=True),
        patch.object(dlg_mod, "write_cert_scan_include_docx_images") as write_docx,
    ):
        yield write_docx


@pytest.fixture(autouse=True)
def _isolate_autofit_preference():
    """列宽开关也不要写进本机设置。"""
    with (
        patch.object(dlg_mod, "read_cert_scan_excel_autofit", return_value=True),
        patch.object(dlg_mod, "write_cert_scan_excel_autofit") as write_fit,
    ):
        yield write_fit


def _make_dialog(qapp: QApplication):
    return dlg_mod.CertRuleSettingsDialog()


def test_dialog_loads_rules_into_table(qapp: QApplication) -> None:
    """打开时把已保存的规则填进表格。"""
    dialog = _make_dialog(qapp)
    try:
        # 未保存过任何规则时展示内置默认规则
        assert dialog._table.rowCount() >= 3
        names = [dialog._table.item(r, 1).text() for r in range(dialog._table.rowCount())]
        assert any("工程师" in n for n in names)
    finally:
        dialog.deleteLater()


def test_collect_roundtrips_table_to_ruleset(qapp: QApplication) -> None:
    """表格内容能还原成与载入时等价的规则集合。"""
    dialog = _make_dialog(qapp)
    try:
        collected = dialog._collect()

        assert collected.default_warn_days == dialog._warn_days.value()
        assert len(collected.rules) == dialog._table.rowCount()
        first = collected.rules[0]
        assert first.name
        assert isinstance(first.strategy, Strategy)
        assert isinstance(first.match_mode, MatchMode)
        payment = next(rule for rule in collected.rules if rule.strategy is Strategy.RECENT_PAYMENTS)
        assert payment.payment_base is PaymentBase.TODAY
        assert payment.include_current_month is False
        assert payment.match_mode is MatchMode.ANY_OF
    finally:
        dialog.deleteLater()


def test_append_and_remove_rule(qapp: QApplication) -> None:
    """新增/删除行后规则数量随之变化。"""
    dialog = _make_dialog(qapp)
    try:
        before = dialog._table.rowCount()
        dialog._append_rule(ValidityRule(name="新加", match_substring="测试"))
        assert dialog._table.rowCount() == before + 1

        dialog._table.setCurrentCell(before, 1)
        dialog._remove_selected()
        assert dialog._table.rowCount() == before
    finally:
        dialog.deleteLater()


def test_empty_substring_blocks_non_extract_rules(qapp: QApplication, _isolate_rules_file) -> None:
    """非「识别日期」策略的规则必须填匹配字符，否则会匹配全部证件。"""
    dialog = _make_dialog(qapp)
    try:
        dialog._table.setRowCount(0)
        dialog._append_rule(
            ValidityRule(
                name="危险规则",
                match_substring="",
                strategy=Strategy.PERMANENT,
            )
        )
        with patch.object(dlg_mod.QMessageBox, "warning") as warn:
            dialog._accept()

        assert warn.called
        assert not _isolate_rules_file.exists(), "校验失败时不应写入文件"
    finally:
        dialog.deleteLater()


def test_accept_saves_rules(qapp: QApplication, _isolate_rules_file: Path) -> None:
    """通过校验后写入规则文件。"""
    dialog = _make_dialog(qapp)
    try:
        dialog._table.setRowCount(0)
        dialog._append_rule(
            ValidityRule(
                name="有效规则",
                match_substring="质量检查员",
                strategy=Strategy.OFFSET_FROM_ISSUE,
                offset_years=5,
            )
        )
        dialog._accept()

        assert _isolate_rules_file.is_file()
        restored = RuleSet.from_json(_isolate_rules_file.read_text(encoding="utf-8"))
        assert len(restored.rules) == 1
        assert restored.rules[0].strategy is Strategy.OFFSET_FROM_ISSUE
        assert restored.rules[0].offset_years == 5
    finally:
        dialog.deleteLater()


def test_priority_column_is_hidden_and_row_order_is_saved(qapp: QApplication) -> None:
    """优先级不再单独成列；表格越靠上的规则，保存后越先匹配。"""
    dialog = _make_dialog(qapp)
    try:
        headers = [
            dialog._table.horizontalHeaderItem(column).text()
            for column in range(dialog._table.columnCount())
        ]
        assert "优先级" not in headers
        dialog._load(
            RuleSet(
                rules=[
                    ValidityRule(name="靠后", match_substring="后", priority=1),
                    ValidityRule(name="靠前", match_substring="前", priority=20),
                ]
            )
        )
        assert dialog._table.item(0, 1).text() == "靠前"
        collected = dialog._collect()
        assert [rule.name for rule in collected.rules] == ["靠前", "靠后"]
        assert collected.rules[0].priority > collected.rules[1].priority
    finally:
        dialog.deleteLater()


def test_word_option_is_saved_on_accept(
    qapp: QApplication,
    _isolate_rules_file: Path,
    _isolate_docx_preference,
) -> None:
    """「同时检查 Word」选项在点确定后写入设置。"""
    dialog = _make_dialog(qapp)
    try:
        assert dialog._include_docx.text().startswith("同时检查 Word 文档")
        dialog._include_docx.setChecked(False)
        dialog._table.setRowCount(0)
        dialog._append_rule(
            ValidityRule(
                name="有效规则",
                match_substring="质量检查员",
                strategy=Strategy.OFFSET_FROM_ISSUE,
                offset_years=5,
            )
        )
        dialog._accept()
        _isolate_docx_preference.assert_called_once_with(False)
        assert _isolate_rules_file.is_file()
    finally:
        dialog.deleteLater()


def test_excel_autofit_option_defaults_on_and_is_saved(
    qapp: QApplication,
    _isolate_autofit_preference,
) -> None:
    """「列宽按内容适应」默认勾选，取消后点确定会记住。"""
    dialog = _make_dialog(qapp)
    try:
        assert dialog._fit_columns.isChecked()
        assert dialog._fit_columns.text() == "输出 Excel 列宽按内容适应"
        dialog._table.setRowCount(0)
        dialog._append_rule(
            ValidityRule(
                name="有效规则",
                match_substring="质量检查员",
                strategy=Strategy.OFFSET_FROM_ISSUE,
                offset_years=5,
            )
        )
        dialog._fit_columns.setChecked(False)
        dialog._accept()
        _isolate_autofit_preference.assert_called_once_with(False)
    finally:
        dialog.deleteLater()


def test_load_cert_rules_falls_back_to_defaults(tmp_path: Path) -> None:
    """规则文件不存在时返回内置默认规则。"""
    missing = tmp_path / "none.json"
    with patch.object(dlg_mod, "rules_file_path", return_value=missing):
        rules = dlg_mod.load_cert_rules()

    assert len(rules.rules) >= 1
    assert any("工程师" in r.name for r in rules.rules)


def test_load_cert_rules_reads_saved_file(tmp_path: Path) -> None:
    """已保存的规则文件优先于默认规则。"""
    path = tmp_path / "saved.json"
    custom = RuleSet(
        rules=[ValidityRule(name="自定义", match_substring="测试", strategy=Strategy.PERMANENT)]
    )
    path.write_text(custom.to_json(), encoding="utf-8")

    with patch.object(dlg_mod, "rules_file_path", return_value=path):
        rules = dlg_mod.load_cert_rules()

    assert [r.name for r in rules.rules] == ["自定义"]


# --------------------------------------------------------------------------- #
# 导入 / 导出改为 Excel
# --------------------------------------------------------------------------- #


def test_export_writes_xlsx_with_rules(
    qapp: QApplication, tmp_path: Path
) -> None:
    """「导出…」写出 Excel 工作簿，内容与表格一致。"""
    from fx_certscan.rule_excel import read_rule_set

    dialog = _make_dialog(qapp)
    target = tmp_path / "导出规则.xlsx"
    try:
        dialog._table.setRowCount(0)
        dialog._append_rule(
            ValidityRule(
                name="质检员",
                match_substring="质量检查员",
                strategy=Strategy.OFFSET_FROM_ISSUE,
                offset_years=5,
            )
        )
        with patch.object(
            editor_mod.QFileDialog, "getSaveFileName", return_value=(str(target), "")
        ), patch.object(editor_mod.QMessageBox, "information"):
            dialog._export_rules()

        assert target.is_file()
        restored = read_rule_set(target)
        assert [rule.name for rule in restored.rule_set.rules] == ["质检员"]
        assert restored.rule_set.rules[0].offset_years == 5
    finally:
        dialog.deleteLater()


def test_export_appends_xlsx_suffix_when_missing(
    qapp: QApplication, tmp_path: Path
) -> None:
    """用户在保存框里没写后缀时补成 .xlsx，避免导出一个 Excel 打不开的文件。"""
    dialog = _make_dialog(qapp)
    target = tmp_path / "没后缀"
    try:
        with patch.object(
            editor_mod.QFileDialog, "getSaveFileName", return_value=(str(target), "")
        ), patch.object(editor_mod.QMessageBox, "information"):
            dialog._export_rules()

        assert (tmp_path / "没后缀.xlsx").is_file()
        assert not target.is_file()
    finally:
        dialog.deleteLater()


def test_import_reads_xlsx_into_table(
    qapp: QApplication, tmp_path: Path
) -> None:
    """「导入…」把 Excel 里的规则填回表格（不落盘，等用户点确定）。"""
    from fx_certscan.rule_excel import write_rule_set

    source = tmp_path / "导入.xlsx"
    write_rule_set(
        RuleSet(
            rules=[
                ValidityRule(
                    name="来自Excel",
                    match_substring="养老保险",
                    strategy=Strategy.RECENT_PAYMENTS,
                    payment_base=PaymentBase.PRINT_MONTH,
                    include_current_month=True,
                )
            ],
            default_warn_days=20,
        ),
        source,
    )

    dialog = _make_dialog(qapp)
    try:
        with patch.object(
            editor_mod.QFileDialog, "getOpenFileName", return_value=(str(source), "")
        ):
            dialog._import_rules()

        assert dialog._table.rowCount() == 1
        assert dialog._table.item(0, 1).text() == "来自Excel"
        assert dialog._warn_days.value() == 20
        collected = dialog._collect()
        rule = collected.rules[0]
        assert rule.payment_base is PaymentBase.PRINT_MONTH
        assert rule.include_current_month is True
    finally:
        dialog.deleteLater()


def test_import_of_bad_file_warns_and_keeps_table(
    qapp: QApplication, tmp_path: Path
) -> None:
    """导入坏文件时提示，并且不清空用户当前的表格。"""
    broken = tmp_path / "坏.xlsx"
    broken.write_bytes(b"not an excel file")

    dialog = _make_dialog(qapp)
    before = dialog._table.rowCount()
    try:
        with patch.object(
            editor_mod.QFileDialog, "getOpenFileName", return_value=(str(broken), "")
        ), patch.object(editor_mod.QMessageBox, "warning") as warn:
            dialog._import_rules()

        assert warn.called
        assert dialog._table.rowCount() == before
    finally:
        dialog.deleteLater()


def test_import_reports_issues_once(
    qapp: QApplication, tmp_path: Path
) -> None:
    """导入有瑕疵时只弹一次汇总提示，不逐条打断。"""
    from openpyxl import Workbook

    source = tmp_path / "缺列.xlsx"
    workbook = Workbook()
    sheet = workbook.active
    sheet.title = "规则"
    sheet.append(["规则名称", "匹配字符", "未知列"])
    sheet.append(["只有三列", "测试", "随便写"])
    workbook.save(source)

    dialog = _make_dialog(qapp)
    try:
        with patch.object(
            editor_mod.QFileDialog, "getOpenFileName", return_value=(str(source), "")
        ), patch.object(editor_mod.QMessageBox, "information") as info:
            dialog._import_rules()

        assert info.called
        text = info.call_args[0][2]
        assert "未出现" in text or "忽略" in text
    finally:
        dialog.deleteLater()


def test_import_legacy_json_still_works(
    qapp: QApplication, tmp_path: Path
) -> None:
    """历史导出的 JSON 仍可导入，不让用户手里的文件失效。"""
    source = tmp_path / "旧规则.json"
    source.write_text(
        RuleSet(
            rules=[ValidityRule(name="旧JSON", match_substring="测试", strategy=Strategy.PERMANENT)]
        ).to_json(),
        encoding="utf-8",
    )

    dialog = _make_dialog(qapp)
    try:
        with patch.object(
            editor_mod.QFileDialog, "getOpenFileName", return_value=(str(source), "")
        ):
            dialog._import_rules()

        assert dialog._table.item(0, 1).text() == "旧JSON"
    finally:
        dialog.deleteLater()

