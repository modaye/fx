"""证件规则设置对话框：加载、收集与校验逻辑。"""

from __future__ import annotations

from pathlib import Path
from unittest.mock import patch

import pytest
from PySide6.QtWidgets import QApplication

from fx_certscan.rules import MatchMode, RuleSet, Strategy, ValidityRule
from fx.ui.dialogs import cert_rule_settings_dialog as dlg_mod


@pytest.fixture(autouse=True)
def _isolate_rules_file(tmp_path: Path):
    """把规则文件重定向到临时目录，避免污染真实配置。"""
    rules_path = tmp_path / "cert_scan_rules.json"
    with patch.object(dlg_mod, "rules_file_path", return_value=rules_path):
        yield rules_path


def _make_dialog(qapp: QApplication):  # noqa: ANN202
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
