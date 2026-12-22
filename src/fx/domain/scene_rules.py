"""通用场景规则：按文件夹名命中功能开关（跨模块复用）。"""

from __future__ import annotations

from dataclasses import dataclass, field


@dataclass(frozen=True, slots=True)
class SceneRule:
    """一条场景规则。

    ``folder_name`` 命中祖先路径中某一文件夹后，即激活 ``feature_ids``。
    """

    rule_id: str
    folder_name: str
    label: str
    feature_ids: tuple[str, ...] = ()


#: 内置规则 ID。
RULE_CROSSING_NET = "crossing_net"
RULE_GENERAL_PLAN = "general_plan"

FEATURE_CROSSING_NET_PANEL = "crossing_net.panel"
FEATURE_GENERAL_PLAN_HINT = "general_plan.hint"
#: 奥维预览中的框选导出、符号标注、指北针、量距等图上工具。
FEATURE_OVITAL_MAP_TOOLS = "ovital.map_tools"

DEFAULT_SCENE_RULES: tuple[SceneRule, ...] = (
    SceneRule(
        rule_id=RULE_CROSSING_NET,
        folder_name="跨越封网",
        label="跨越封网",
        feature_ids=(FEATURE_CROSSING_NET_PANEL,),
    ),
    SceneRule(
        rule_id=RULE_GENERAL_PLAN,
        folder_name="总平面图",
        label="总平面图",
        feature_ids=(FEATURE_GENERAL_PLAN_HINT, FEATURE_OVITAL_MAP_TOOLS),
    ),
)


@dataclass(frozen=True, slots=True)
class SceneHit:
    """路径命中结果（取距文件最近的一条规则）。"""

    rule: SceneRule
    folder_index: int
    folder_id: str | None = None


def match_nearest_scene(
    ancestor_names_root_to_leaf: list[str],
    rules: tuple[SceneRule, ...] | list[SceneRule],
    *,
    ancestor_ids_root_to_leaf: list[str] | None = None,
) -> SceneHit | None:
    """从叶到根找最近命中的场景规则；无命中返回 ``None``。"""
    if not ancestor_names_root_to_leaf or not rules:
        return None
    by_name = {r.folder_name: r for r in rules if r.folder_name.strip()}
    for index in range(len(ancestor_names_root_to_leaf) - 1, -1, -1):
        name = ancestor_names_root_to_leaf[index]
        rule = by_name.get(name)
        if rule is None:
            continue
        folder_id = None
        if ancestor_ids_root_to_leaf is not None and 0 <= index < len(ancestor_ids_root_to_leaf):
            folder_id = ancestor_ids_root_to_leaf[index]
        return SceneHit(rule=rule, folder_index=index, folder_id=folder_id)
    return None


def features_for_hit(hit: SceneHit | None) -> frozenset[str]:
    """命中规则对应的功能开关集合。"""
    if hit is None:
        return frozenset()
    return frozenset(hit.rule.feature_ids)


def rules_to_dicts(rules: tuple[SceneRule, ...] | list[SceneRule]) -> list[dict[str, object]]:
    """序列化规则列表。"""
    return [
        {
            "rule_id": r.rule_id,
            "folder_name": r.folder_name,
            "label": r.label,
            "feature_ids": list(r.feature_ids),
        }
        for r in rules
    ]


def rules_from_dicts(raw: list[dict[str, object]] | None) -> tuple[SceneRule, ...]:
    """反序列化；空则回退默认。"""
    if not raw:
        return DEFAULT_SCENE_RULES
    out: list[SceneRule] = []
    for item in raw:
        rule_id = str(item.get("rule_id", "")).strip()
        folder = str(item.get("folder_name", "")).strip()
        if not rule_id or not folder:
            continue
        feats = item.get("feature_ids") or ()
        if isinstance(feats, str):
            feature_ids = tuple(x.strip() for x in feats.split(",") if x.strip())
        else:
            feature_ids = tuple(str(x) for x in feats)
        out.append(
            SceneRule(
                rule_id=rule_id,
                folder_name=folder,
                label=str(item.get("label", rule_id)),
                feature_ids=feature_ids,
            )
        )
    return tuple(out) if out else DEFAULT_SCENE_RULES


def merge_rule_folder_name(
    rules: tuple[SceneRule, ...],
    rule_id: str,
    folder_name: str,
) -> tuple[SceneRule, ...]:
    """更新某条规则的文件夹名（用于跨越封网设置与通用规则对齐）。"""
    folder_name = folder_name.strip()
    if not folder_name:
        return rules
    updated: list[SceneRule] = []
    found = False
    for rule in rules:
        if rule.rule_id == rule_id:
            updated.append(
                SceneRule(
                    rule_id=rule.rule_id,
                    folder_name=folder_name,
                    label=rule.label,
                    feature_ids=rule.feature_ids,
                )
            )
            found = True
        else:
            updated.append(rule)
    if not found:
        updated.append(
            SceneRule(
                rule_id=rule_id,
                folder_name=folder_name,
                label=rule_id,
                feature_ids=(),
            )
        )
    return tuple(updated)


def enrich_scene_rules(rules: tuple[SceneRule, ...] | list[SceneRule]) -> tuple[SceneRule, ...]:
    """
    把内置规则的默认功能开关并进已持久化的规则。

    用户改过文件夹名后仍保留其配置；新增的内置 feature 不会因旧 QSettings
    缺字段而永久失联。未知 ``rule_id`` 原样保留。
    """
    defaults = {rule.rule_id: rule for rule in DEFAULT_SCENE_RULES}
    seen: set[str] = set()
    out: list[SceneRule] = []
    for rule in rules:
        seen.add(rule.rule_id)
        default = defaults.get(rule.rule_id)
        if default is None:
            out.append(rule)
            continue
        merged = tuple(dict.fromkeys((*rule.feature_ids, *default.feature_ids)))
        out.append(
            SceneRule(
                rule_id=rule.rule_id,
                folder_name=rule.folder_name or default.folder_name,
                label=rule.label or default.label,
                feature_ids=merged,
            )
        )
    for rule_id, default in defaults.items():
        if rule_id not in seen:
            out.append(default)
    return tuple(out)


__all__ = [
    "DEFAULT_SCENE_RULES",
    "FEATURE_CROSSING_NET_PANEL",
    "FEATURE_GENERAL_PLAN_HINT",
    "FEATURE_OVITAL_MAP_TOOLS",
    "RULE_CROSSING_NET",
    "RULE_GENERAL_PLAN",
    "SceneHit",
    "SceneRule",
    "enrich_scene_rules",
    "features_for_hit",
    "match_nearest_scene",
    "merge_rule_folder_name",
    "rules_from_dicts",
    "rules_to_dicts",
]
