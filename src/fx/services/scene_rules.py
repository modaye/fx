"""场景规则解析：从 VFS 节点祖先路径命中功能开关。"""

from __future__ import annotations

from dataclasses import dataclass

from fx.domain.scene_rules import (
    DEFAULT_SCENE_RULES,
    SceneHit,
    SceneRule,
    features_for_hit,
    match_nearest_scene,
)
from fx.domain.dtos import NodeDTO
from fx.services.virtual_fs import ROOT_NODE_ID, VirtualFsService


@dataclass(frozen=True, slots=True)
class ResolvedScene:
    """节点路径解析结果。"""

    hit: SceneHit | None
    features: frozenset[str]
    folder_names: tuple[str, ...]
    folder_ids: tuple[str, ...]
    node: NodeDTO


def ancestor_folders(
    vfs: VirtualFsService,
    node_id: str,
) -> tuple[list[str], list[str]]:
    """返回文件节点的祖先文件夹（根→叶，不含文件自身）。"""
    names: list[str] = []
    ids: list[str] = []
    cur = vfs.get(node_id)
    if cur is None:
        return [], []
    # 若是文件，从父级开始
    if cur.is_file:
        parent_id = cur.parent_id
        cur = vfs.get(parent_id) if parent_id else None
    guard = 0
    while cur is not None and guard < 64:
        if cur.id != ROOT_NODE_ID:
            names.append(cur.name)
            ids.append(cur.id)
        parent_id = cur.parent_id
        if not parent_id:
            break
        cur = vfs.get(parent_id)
        guard += 1
    names.reverse()
    ids.reverse()
    return names, ids


def resolve_scene_for_node(
    vfs: VirtualFsService,
    node_id: str,
    rules: tuple[SceneRule, ...] | list[SceneRule] | None = None,
) -> ResolvedScene | None:
    """解析节点所属场景；节点不存在返回 ``None``。"""
    node = vfs.get(node_id)
    if node is None:
        return None
    rule_set = tuple(rules) if rules is not None else DEFAULT_SCENE_RULES
    names, ids = ancestor_folders(vfs, node_id)
    hit = match_nearest_scene(names, rule_set, ancestor_ids_root_to_leaf=ids)
    return ResolvedScene(
        hit=hit,
        features=features_for_hit(hit),
        folder_names=tuple(names),
        folder_ids=tuple(ids),
        node=node,
    )


def has_feature(
    vfs: VirtualFsService,
    node_id: str,
    feature_id: str,
    rules: tuple[SceneRule, ...] | list[SceneRule] | None = None,
) -> bool:
    """节点是否激活某功能开关。"""
    resolved = resolve_scene_for_node(vfs, node_id, rules)
    if resolved is None:
        return False
    return feature_id in resolved.features


__all__ = [
    "ResolvedScene",
    "ancestor_folders",
    "has_feature",
    "resolve_scene_for_node",
]
