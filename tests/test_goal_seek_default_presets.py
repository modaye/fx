"""内置求解规则必须能对上实际工程表，否则用户装好就看不到「变量求解」按钮。

历史缺陷：默认规则假设表头写作「落线-状态方程 / 落线δn」与「封网后-状态方程 / 封网后δn」，
而实际工程表的列名是「设计手册落线后状态-方程B / 设计手册落线后δn-变量B」与
「设计手册封网后方程式 / 设计手册封网后δn」，连字符位置和「状态」二字都对不上，
两条默认规则在真实表上一列也命中不了。

本测试用真实工程表的表头快照（去掉与求解无关的列）锁住默认规则的语义。
"""

from __future__ import annotations

import pytest
from PySide6.QtCore import QSettings

from fx.domain.goal_seek import GoalSeekPreset, match_preset_to_headers, match_presets_to_headers
from fx.ui.user_preferences import read_goal_seek_presets

# 摘自「单变量求解测试文件.xlsx」的求解相关列（真实表头，共 1543 / 1551 列）。
_LUOXIAN_HEADERS = [
    "档号",
    "绝缘绳网宽度B",
    "跨越档档距Lk",
    "封网档距l",
    "导则落线后a",
    "导则落线后b",
    "导则落线后H2",
    "导则落线后",
    "设计手册落线后a",
    "设计手册落线后b",
    "设计手册落线后δn-变量B",
    "设计手册落线后状态-方程B",
    "设计手册落线后H4",
]

_FENGWANG_HEADERS = [
    "档号",
    "封网档距l",
    "封网高差h",
    "导则封网后a",
    "导则封网后b",
    "导则封网后H1",
    "导则封网后方程式",
    "封网后Km",
    "封网后Kn",
    "封网后δm",
    "设计手册封网后a",
    "设计手册封网后b",
    "设计手册封网后δn",
    "设计手册封网后方程式",
    "设计手册封网后H3",
]

_EXPECTED = {
    "落线后": ("设计手册落线后状态-方程B", "设计手册落线后δn-变量B"),
    "封网后": ("设计手册封网后方程式", "设计手册封网后δn"),
}


def _preset_by_label(label: str) -> GoalSeekPreset:
    for preset in read_goal_seek_presets():
        if preset.label == label:
            return preset
    raise AssertionError(f"内置默认规则缺少「{label}」")


@pytest.fixture(autouse=True)
def _isolate_qsettings(tmp_path, qapp):
    """确保读到的是内置默认规则，而不是本机已保存的配置。"""
    QSettings.setDefaultFormat(QSettings.Format.IniFormat)
    QSettings.setPath(QSettings.Format.IniFormat, QSettings.Scope.UserScope, str(tmp_path))
    yield
    settings = QSettings()
    settings.clear()
    settings.sync()


@pytest.mark.parametrize(("sheet_label", "headers"), [
    ("落线后", _LUOXIAN_HEADERS),
    ("封网后", _FENGWANG_HEADERS),
])
def test_builtin_preset_matches_real_project_headers(sheet_label: str, headers: list[str]) -> None:
    """默认规则必须在真实工程表上唯一命中公式列与变量列。"""
    expected_goal, expected_var = _EXPECTED[sheet_label]

    fit = match_preset_to_headers(headers, _preset_by_label(sheet_label))

    assert fit.matched is not None, fit.explanation
    assert fit.matched.goal_header == expected_goal
    assert fit.matched.var_header == expected_var


def test_builtin_preset_label_matches_generation_flow() -> None:
    """按钮文案由显示名生成，默认显示名要与实际业务叫法一致。"""
    labels = [preset.label for preset in read_goal_seek_presets()]
    assert "落线后" in labels
    assert "封网后" in labels


def test_builtin_presets_do_not_collide_on_one_sheet() -> None:
    """同一张表里不应让两条默认规则抢同一列。"""
    matched = match_presets_to_headers(_LUOXIAN_HEADERS, read_goal_seek_presets())

    assert len(matched) == 1
    assert matched[0].preset.label == "落线后"


def test_loose_prefix_would_be_ambiguous_on_fengwang_sheet() -> None:
    """回归说明：不加「设计手册」前缀会同时命中导则列，按钮因此不出现。"""
    loose = GoalSeekPreset(
        id="loose",
        label="封网后",
        goal_header_pattern=r"封网后方程式",
        var_header_pattern=r"封网后δn",
    )
    fit = match_preset_to_headers(_FENGWANG_HEADERS, loose)

    assert fit.matched is None
    assert "匹配到多列" in fit.explanation
