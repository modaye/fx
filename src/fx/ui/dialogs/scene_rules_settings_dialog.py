"""通用场景规则设置：按文件夹名启用跨越封网、奥维图上工具等。"""

from __future__ import annotations

from dataclasses import replace

from PySide6.QtWidgets import (
    QDialog,
    QDialogButtonBox,
    QFormLayout,
    QLabel,
    QLineEdit,
    QMessageBox,
    QVBoxLayout,
    QWidget,
)

from fx.features.crossing_net.domain.crossing_net import normalize_prefs
from fx.domain.scene_rules import (
    RULE_CROSSING_NET,
    RULE_GENERAL_PLAN,
    SceneRule,
    merge_rule_folder_name,
)
from fx.features.crossing_net.presentation.prefs import (
    read_crossing_net_prefs,
    read_scene_rules,
    write_crossing_net_prefs,
    write_scene_rules,
)

__all__ = ["SceneRulesSettingsDialog"]


class SceneRulesSettingsDialog(QDialog):
    """编辑各场景规则匹配的文件夹名。改名后需重新打开对应文件页签。"""

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setWindowTitle("场景规则设置")
        self.setMinimumWidth(480)

        rules = {rule.rule_id: rule for rule in read_scene_rules()}
        crossing = rules.get(RULE_CROSSING_NET)
        general = rules.get(RULE_GENERAL_PLAN)

        layout = QVBoxLayout(self)
        hint = QLabel(
            "文件祖先路径中出现下列文件夹名时，启用对应能力。"
            "可按工程习惯改名；已有目录不会自动重命名。"
            "保存后请关闭并重新打开地图 / DWG 页签，工具栏才会刷新。"
        )
        hint.setWordWrap(True)
        layout.addWidget(hint)

        form = QFormLayout()
        self._crossing = QLineEdit(crossing.folder_name if crossing else "跨越封网")
        self._crossing.setPlaceholderText("例如：跨越封网")
        self._crossing.setToolTip("命中后显示跨越封网面板（与「跨越封网设置」中的场景文件夹名同步）。")
        self._general = QLineEdit(general.folder_name if general else "总平面图")
        self._general.setPlaceholderText("例如：总平面图")
        self._general.setToolTip("命中后显示奥维框选导出、指北针、量距、符号标注等图上工具。")
        form.addRow("跨越封网文件夹名", self._crossing)
        form.addRow("总平面图文件夹名", self._general)
        layout.addLayout(form)

        detail = QLabel(
            "说明：缩放、平移、适应范围与卫星影像始终可用；"
            "框选导出 / 指北针 / 画线 / 量距 / 符号面板仅在「总平面图」规则命中时显示。"
        )
        detail.setWordWrap(True)
        detail.setProperty("secondary", True)
        layout.addWidget(detail)

        buttons = QDialogButtonBox(
            QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel
        )
        buttons.accepted.connect(self._accept)
        buttons.rejected.connect(self.reject)
        layout.addWidget(buttons)

    def _accept(self) -> None:
        crossing_name = self._crossing.text().strip()
        general_name = self._general.text().strip()
        if not crossing_name or not general_name:
            QMessageBox.warning(self, "无法保存", "文件夹名不能为空。")
            return
        if crossing_name == general_name:
            QMessageBox.warning(self, "无法保存", "两个场景的文件夹名不能相同，否则无法区分能力。")
            return

        rules = read_scene_rules()
        rules = merge_rule_folder_name(rules, RULE_CROSSING_NET, crossing_name)
        rules = merge_rule_folder_name(rules, RULE_GENERAL_PLAN, general_name)
        write_scene_rules(_dedupe_by_rule_id(rules))

        prefs = read_crossing_net_prefs()
        if prefs.scene_folder_name != crossing_name:
            write_crossing_net_prefs(
                normalize_prefs(replace(prefs, scene_folder_name=crossing_name))
            )
        self.accept()


def _dedupe_by_rule_id(rules: tuple[SceneRule, ...] | list[SceneRule]) -> tuple[SceneRule, ...]:
    """同一 rule_id 只保留最后一次，避免合并时重复。"""
    by_id: dict[str, SceneRule] = {}
    for rule in rules:
        by_id[rule.rule_id] = rule
    return tuple(by_id.values())
