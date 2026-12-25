"""跨越封网与场景规则偏好。

这是 Feature 的公开设置入口。其他 Feature 经 Application API 读取，
不直接导入本 Feature 的 Presentation 内部模块。
真正的 QSettings 仍由 SettingsStore 提供。
"""

from __future__ import annotations

import json

from fx.domain.scene_rules import (
    DEFAULT_SCENE_RULES,
    RULE_CROSSING_NET,
    SceneRule,
    enrich_scene_rules,
    merge_rule_folder_name,
    rules_from_dicts,
    rules_to_dicts,
)
from fx.features.crossing_net.domain.crossing_net import (
    CrossingNetPrefs,
    normalize_prefs,
    prefs_from_dict,
    prefs_to_dict,
)
from fx.presentation.settings_values import settings_store as user_settings

_SETTINGS_KEY = "preferences/crossing_net_prefs"
_SETTINGS_KEY_SCENE_RULES = "preferences/scene_rules"


def read_crossing_net_prefs() -> CrossingNetPrefs:
    """读取跨越封网偏好；缺失时返回默认。"""
    settings = user_settings()
    raw = settings.value(_SETTINGS_KEY, "")
    if not raw:
        return CrossingNetPrefs()
    try:
        if isinstance(raw, str):
            data = json.loads(raw)
        elif isinstance(raw, dict):
            data = raw
        else:
            return CrossingNetPrefs()
        if not isinstance(data, dict):
            return CrossingNetPrefs()
        return prefs_from_dict(data)
    except (TypeError, ValueError, json.JSONDecodeError):
        return CrossingNetPrefs()


def write_crossing_net_prefs(prefs: CrossingNetPrefs) -> None:
    """持久化跨越封网偏好，并同步场景规则里的跨越封网文件夹名。"""
    cleaned = normalize_prefs(prefs)
    settings = user_settings()
    settings.setValue(_SETTINGS_KEY, json.dumps(prefs_to_dict(cleaned), ensure_ascii=False))
    rules = read_scene_rules()
    write_scene_rules(merge_rule_folder_name(rules, RULE_CROSSING_NET, cleaned.scene_folder_name))
    settings.sync()


def read_scene_rules() -> tuple[SceneRule, ...]:
    """读取通用场景规则，并并入内置默认功能开关。"""
    settings = user_settings()
    raw = settings.value(_SETTINGS_KEY_SCENE_RULES, "")
    if not raw:
        prefs = read_crossing_net_prefs()
        return merge_rule_folder_name(
            DEFAULT_SCENE_RULES,
            RULE_CROSSING_NET,
            prefs.scene_folder_name,
        )
    try:
        if isinstance(raw, str):
            data = json.loads(raw)
        else:
            data = raw
        if not isinstance(data, list):
            return DEFAULT_SCENE_RULES
        return enrich_scene_rules(rules_from_dicts(data))
    except (TypeError, ValueError, json.JSONDecodeError):
        return DEFAULT_SCENE_RULES


def write_scene_rules(rules: tuple[SceneRule, ...] | list[SceneRule]) -> None:
    """持久化场景规则。"""
    settings = user_settings()
    settings.setValue(
        _SETTINGS_KEY_SCENE_RULES,
        json.dumps(rules_to_dicts(tuple(rules)), ensure_ascii=False),
    )
    settings.sync()


__all__ = [
    "read_crossing_net_prefs",
    "read_scene_rules",
    "write_crossing_net_prefs",
    "write_scene_rules",
]
