"""场景规则设置：文件夹名校验与持久化。"""

from __future__ import annotations

from pathlib import Path

import pytest
from PySide6.QtCore import QSettings
from PySide6.QtWidgets import QDialog, QMessageBox

from fx.domain.scene_rules import (
    DEFAULT_SCENE_RULES,
    FEATURE_OVITAL_MAP_TOOLS,
    RULE_GENERAL_PLAN,
)
from fx.features.crossing_net.presentation.prefs import read_scene_rules, write_scene_rules
from fx.ui.dialogs.scene_rules_settings_dialog import SceneRulesSettingsDialog


@pytest.fixture
def isolated_settings(tmp_path: Path) -> None:
    """把 QSettings 指到临时目录，避免改本机配置。"""
    QSettings.setDefaultFormat(QSettings.Format.IniFormat)
    QSettings.setPath(QSettings.Format.IniFormat, QSettings.Scope.UserScope, str(tmp_path))
    write_scene_rules(DEFAULT_SCENE_RULES)


def test_scene_rules_dialog_saves_general_plan_folder(qapp, isolated_settings) -> None:
    """改总平面文件夹名后，read_scene_rules 应读到新名且仍带 ovital 开关。"""
    del qapp, isolated_settings
    dialog = SceneRulesSettingsDialog()
    dialog._general.setText("平面布置")  # noqa: SLF001
    dialog._crossing.setText("跨越封网")  # noqa: SLF001
    dialog._accept()  # noqa: SLF001
    assert dialog.result() == int(QDialog.DialogCode.Accepted)

    rules = {r.rule_id: r for r in read_scene_rules()}
    assert rules[RULE_GENERAL_PLAN].folder_name == "平面布置"
    assert FEATURE_OVITAL_MAP_TOOLS in rules[RULE_GENERAL_PLAN].feature_ids


def test_scene_rules_dialog_rejects_duplicate_names(qapp, isolated_settings) -> None:
    del qapp, isolated_settings
    dialog = SceneRulesSettingsDialog()
    dialog._general.setText("同名")  # noqa: SLF001
    dialog._crossing.setText("同名")  # noqa: SLF001
    warned: list[str] = []

    def _fake_warning(_parent, title, text):  # noqa: ANN001
        warned.append(f"{title}:{text}")
        return QMessageBox.StandardButton.Ok

    import fx.ui.dialogs.scene_rules_settings_dialog as mod

    original = mod.QMessageBox.warning
    mod.QMessageBox.warning = staticmethod(_fake_warning)  # type: ignore[assignment]
    try:
        dialog._accept()  # noqa: SLF001
    finally:
        mod.QMessageBox.warning = original  # type: ignore[assignment]
    assert warned
    assert dialog.result() != int(QDialog.DialogCode.Accepted)
