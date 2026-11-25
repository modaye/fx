"""
Excel 单变量求解（Goal Seek）预设与表头匹配领域模型。
"""

from __future__ import annotations

import re
import uuid
from dataclasses import dataclass
from typing import Any


@dataclass(frozen=True)
class GoalSeekPreset:
    """
    全局求解规则：用正则匹配工作表第 1 行表头中的公式列与变量列。

    Attributes:
        id: 稳定标识（持久化列表内唯一）。
        label: 求解按钮显示名，如「封网后」→ 按钮文案「封网后(变量)求解」。
        goal_header_pattern: 公式列（目标单元格）表头正则。
        var_header_pattern: 可变单元格列表头正则。
        goal_value: Goal Seek 目标值（常为 0）。
    """

    id: str
    label: str
    goal_header_pattern: str
    var_header_pattern: str
    goal_value: float = 0.0


@dataclass(frozen=True)
class MatchedGoalSeek:
    """当前工作表表头与某条预设的唯一匹配结果。"""

    preset: GoalSeekPreset
    goal_header: str
    var_header: str


def new_preset_id() -> str:
    """生成新预设 id。"""
    return uuid.uuid4().hex[:12]


def preset_to_dict(p: GoalSeekPreset) -> dict[str, Any]:
    """序列化为 JSON 友好 dict。"""
    return {
        "id": p.id,
        "label": p.label,
        "goal_header_pattern": p.goal_header_pattern,
        "var_header_pattern": p.var_header_pattern,
        "goal_value": p.goal_value,
    }


def preset_from_dict(raw: dict[str, Any]) -> GoalSeekPreset | None:
    """从 dict 解析预设；字段不全或正则不合法时返回 None。"""
    try:
        pid = str(raw.get("id") or "").strip()
        goal_pat = str(raw.get("goal_header_pattern") or "").strip()
        var_pat = str(raw.get("var_header_pattern") or "").strip()
        if not pid or not goal_pat or not var_pat:
            return None
        re.compile(goal_pat)
        re.compile(var_pat)
        label = str(raw.get("label") or "").strip()
        goal_value = float(raw.get("goal_value", 0.0))
        return GoalSeekPreset(
            id=pid,
            label=label,
            goal_header_pattern=goal_pat,
            var_header_pattern=var_pat,
            goal_value=goal_value,
        )
    except (TypeError, ValueError, re.error):
        return None


@dataclass(frozen=True)
class PresetHeaderMatch:
    """一条求解规则相对当前表头的对照结果。"""

    preset: GoalSeekPreset
    matched: MatchedGoalSeek | None
    """公式列与变量列都唯一命中时才有值，此时可以直接求解。"""
    explanation: str
    """给按钮提示和点击说明用的表头对照结果。"""


def match_preset_to_headers(headers: list[str], preset: GoalSeekPreset) -> PresetHeaderMatch:
    """
    用一条规则对照表头。

    公式列、变量列都只命中一列时可以求解；否则 ``matched`` 为空，
    ``explanation`` 说明没命中还是命中了多列。
    """
    try:
        goal_re = re.compile(preset.goal_header_pattern)
        var_re = re.compile(preset.var_header_pattern)
    except re.error as exc:
        return PresetHeaderMatch(preset, None, f"正则无法使用：{exc}")
    goal_hits = [header for header in headers if goal_re.search(header)]
    var_hits = [header for header in headers if var_re.search(header)]
    if len(goal_hits) == 1 and len(var_hits) == 1:
        matched = MatchedGoalSeek(preset=preset, goal_header=goal_hits[0], var_header=var_hits[0])
        explanation = (
            f"公式列：{matched.goal_header}\n"
            f"变量列：{matched.var_header}\n"
            f"目标值：{preset.goal_value}"
        )
        return PresetHeaderMatch(preset, matched, explanation)
    return PresetHeaderMatch(
        preset,
        None,
        "当前工作表的表头还不能唯一对应这条规则。\n"
        f"{_header_hit_text('公式列', goal_hits)}\n"
        f"{_header_hit_text('变量列', var_hits)}",
    )


def _header_hit_text(label: str, hits: list[str]) -> str:
    """把一列正则的命中情况写成一句说明。"""
    if not hits:
        return f"{label}：没有匹配到表头"
    if len(hits) == 1:
        return f"{label}：{hits[0]}"
    shown = "、".join(hits[:6])
    if len(hits) > 6:
        shown += f" 等 {len(hits)} 列"
    return f"{label}：匹配到多列（{shown}）"


@dataclass(frozen=True)
class GoalSeekCellRole:
    """
    求解前对「公式列 / 变量列」做一次角色体检的结论。

    Excel 的 Goal Seek 要求目标单元格必须是公式、可变单元格必须是可直接改写的值。
    规则把两列填反时，Excel 会直接抛「引用无效」，表现为全部行失败却不说明原因；
    这里先把两列的真实角色判定出来，好在界面上直接指出填反了。
    """

    goal_is_formula: bool
    var_is_formula: bool
    goal_sample: str
    """判定时看到的公式列样例行，便于提示里回显。"""
    var_sample: str
    """判定时看到的变量列样例行。"""

    @property
    def looks_swapped(self) -> bool:
        """公式列其实是常量、变量列其实是公式——典型的两列填反。"""
        return not self.goal_is_formula and self.var_is_formula

    @property
    def is_usable(self) -> bool:
        """目标列是公式、变量列不是公式，才可以执行 Goal Seek。"""
        return self.goal_is_formula and not self.var_is_formula

    def problem_text(self) -> str | None:
        """不可用时给出能指导用户改配置的说明；可用时返回 ``None``。"""
        if self.looks_swapped:
            return (
                "公式列与变量列填反了："
                f"「{self.goal_sample}」是常量/数值列，不能作为目标单元格；"
                f"「{self.var_sample}」才是公式列。"
                "请在「Excel 变量求解规则」里把两段正则互换。"
            )
        if not self.goal_is_formula and not self.var_is_formula:
            return (
                "两列都不是公式：Goal Seek 的目标单元格必须含有公式。"
                f"公式列当前指向「{self.goal_sample}」。"
            )
        if self.var_is_formula:
            return (
                "变量列指向了公式列：Goal Seek 只能改写常量单元格，否则会覆盖公式。"
                f"变量列当前指向「{self.var_sample}」。"
            )
        return None



def match_presets_to_headers(
    headers: list[str],
    presets: list[GoalSeekPreset],
) -> list[MatchedGoalSeek]:
    """
    在完整表头列表中为每条预设寻找**唯一**公式列与变量列。

    若某条预设匹配到 0 个或多于 1 个公式列/变量列，则跳过该预设。
    """
    matched: list[MatchedGoalSeek] = []
    for preset in presets:
        fit = match_preset_to_headers(headers, preset)
        if fit.matched is not None:
            matched.append(fit.matched)
    return matched


__all__ = [
    "GoalSeekCellRole",
    "GoalSeekPreset",
    "MatchedGoalSeek",
    "PresetHeaderMatch",
    "match_preset_to_headers",
    "match_presets_to_headers",
    "new_preset_id",
    "preset_from_dict",
    "preset_to_dict",
]
