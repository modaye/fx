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


def match_presets_to_headers(
    headers: list[str],
    presets: list[GoalSeekPreset],
) -> list[MatchedGoalSeek]:
    """
    在完整表头列表中为每条预设寻找**唯一**公式列与变量列。

    若某条预设匹配到 0 个或多于 1 个公式列/变量列，则跳过该预设。
    """
    results: list[MatchedGoalSeek] = []
    for preset in presets:
        try:
            goal_re = re.compile(preset.goal_header_pattern)
            var_re = re.compile(preset.var_header_pattern)
        except re.error:
            continue
        goal_hits = [h for h in headers if goal_re.search(h)]
        var_hits = [h for h in headers if var_re.search(h)]
        if len(goal_hits) != 1 or len(var_hits) != 1:
            continue
        results.append(
            MatchedGoalSeek(
                preset=preset,
                goal_header=goal_hits[0],
                var_header=var_hits[0],
            ),
        )
    return results


__all__ = [
    "GoalSeekPreset",
    "MatchedGoalSeek",
    "match_presets_to_headers",
    "new_preset_id",
    "preset_from_dict",
    "preset_to_dict",
]
