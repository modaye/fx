"""生成文档规则对话框：三列加载、收集与保存，并兼容历史两列配置。"""

from __future__ import annotations

import pytest
from PySide6.QtWidgets import QApplication, QTableWidgetItem

from fx.domain.generation_rules import DocumentGenerationRule
from fx.ui.dialogs import document_generation_settings_dialog as dlg_mod


@pytest.fixture
def stored_rules(monkeypatch: pytest.MonkeyPatch) -> dict[str, list[DocumentGenerationRule]]:
    """隔离 QSettings：用内存字典充当持久化，记录写回的规则。"""
    state: dict[str, list[DocumentGenerationRule]] = {
        "rules": [
            DocumentGenerationRule(
                id="luoxian",
                label="落线",
                header_pattern=r"^落线模板$",
                filename_header_pattern=r"^落线保存名$",
            ),
        ],
    }
    monkeypatch.setattr(dlg_mod, "read_document_generation_rules", lambda: list(state["rules"]))
    monkeypatch.setattr(
        dlg_mod,
        "write_document_generation_rules",
        lambda rules: state.__setitem__("rules", list(rules)),
    )
    return state


def _make_dialog() -> dlg_mod.DocumentGenerationSettingsDialog:
    return dlg_mod.DocumentGenerationSettingsDialog()


def test_dialog_loads_all_three_columns(qapp: QApplication, stored_rules) -> None:
    dialog = _make_dialog()
    try:
        assert dialog._table.columnCount() == 3
        assert dialog._table.rowCount() == 1
        assert dialog._table.item(0, dialog._COL_LABEL).text() == "落线"
        assert dialog._table.item(0, dialog._COL_PATTERN).text() == r"^落线模板$"
        assert dialog._table.item(0, dialog._COL_FILENAME_PATTERN).text() == r"^落线保存名$"
    finally:
        dialog.deleteLater()


def test_collect_roundtrips_filename_pattern(qapp: QApplication, stored_rules) -> None:
    dialog = _make_dialog()
    try:
        collected = dialog._collect_rules()

        assert len(collected) == 1
        assert collected[0].filename_header_pattern == r"^落线保存名$"
        assert collected[0].id == "luoxian"
    finally:
        dialog.deleteLater()


def test_accept_persists_filename_pattern(qapp: QApplication, stored_rules) -> None:
    dialog = _make_dialog()
    try:
        dialog._on_accept()

        saved = stored_rules["rules"]
        assert len(saved) == 1
        assert saved[0].filename_header_pattern == r"^落线保存名$"
    finally:
        dialog.deleteLater()


def test_blank_filename_pattern_is_allowed(qapp: QApplication, stored_rules) -> None:
    """保存列留空表示沿用内置正则，不应被校验拦下。"""
    dialog = _make_dialog()
    try:
        dialog._table.setItem(0, dialog._COL_FILENAME_PATTERN, QTableWidgetItem(""))
        dialog._on_accept()

        assert stored_rules["rules"][0].filename_header_pattern == ""
    finally:
        dialog.deleteLater()


def test_invalid_filename_pattern_blocks_accept(qapp: QApplication, stored_rules, monkeypatch) -> None:
    warnings: list[str] = []
    monkeypatch.setattr(
        dlg_mod.QMessageBox,
        "warning",
        lambda _parent, _title, text: warnings.append(text),
    )
    dialog = _make_dialog()
    try:
        dialog._table.setItem(0, dialog._COL_FILENAME_PATTERN, QTableWidgetItem("[unclosed"))
        dialog._on_accept()

        assert warnings
        assert "保存列正则" in warnings[0]
        # 校验失败时不得写回配置
        assert stored_rules["rules"][0].filename_header_pattern == r"^落线保存名$"
    finally:
        dialog.deleteLater()


def test_empty_template_pattern_blocks_accept(qapp: QApplication, stored_rules, monkeypatch) -> None:
    warnings: list[str] = []
    monkeypatch.setattr(
        dlg_mod.QMessageBox,
        "warning",
        lambda _parent, _title, text: warnings.append(text),
    )
    dialog = _make_dialog()
    try:
        dialog._table.setItem(0, dialog._COL_PATTERN, QTableWidgetItem("  "))
        dialog._on_accept()

        assert warnings
        assert "模板列正则不能为空" in warnings[0]
    finally:
        dialog.deleteLater()
