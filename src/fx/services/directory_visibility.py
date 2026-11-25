"""
目录树与文件夹浏览的 UI 可见性策略（不修改 VFS 数据）。
"""

from __future__ import annotations

from collections import defaultdict
from functools import lru_cache
from typing import TYPE_CHECKING

from fx.settings import FxAppSettings, get_app_settings

if TYPE_CHECKING:
    from fx.domain.dtos import NodeDTO
    from fx.services.virtual_fs import VirtualFsService

from fx.services.virtual_fs import ROOT_NODE_ID


class DirectoryVisibilityPolicy:
    """
    根据应用配置决定节点是否在目录树/文件夹浏览中展示。

    隐藏规则：自根向下，若某文件夹名称命中「精确名」或「正则」之一，
    则该文件夹及其全部后代视为 obscured；``debug`` 为 True 时不隐藏。
    """

    def __init__(self, settings: FxAppSettings) -> None:
        self._settings = settings
        self._exact = settings.hidden_folder_names
        self._patterns = settings.compiled_hidden_patterns

    @property
    def show_all(self) -> bool:
        """调试模式：不隐藏任何目录。"""
        return self._settings.debug

    @property
    def settings(self) -> FxAppSettings:
        return self._settings

    def folder_name_matches_hidden(self, folder_name: str) -> bool:
        """文件夹名称是否应隐藏。"""
        if self.show_all:
            return False
        if folder_name in self._exact:
            return True
        if not self._patterns:
            return False
        return any(pat.search(folder_name) for pat in self._patterns)

    def is_obscured(self, node_id: str, vfs: VirtualFsService) -> bool:
        """
        节点是否应从目录树/文件夹浏览中隐藏。

        沿父链检查每个文件夹名称；任一层匹配则整支子树不可见。
        """
        if self.show_all:
            return False
        if not self._exact and not self._patterns:
            return False
        cur: str | None = node_id
        while cur and cur != ROOT_NODE_ID:
            node = vfs.get(cur)
            if node is None:
                return False
            if node.is_folder and self.folder_name_matches_hidden(node.name):
                return True
            cur = node.parent_id
        return False

    def filter_nodes(self, nodes: list, vfs: VirtualFsService) -> list:
        """过滤直接子节点列表，仅保留 UI 可见项。"""
        if self.show_all or (not self._exact and not self._patterns):
            return nodes
        return [n for n in nodes if not self.is_obscured(n.id, vfs)]

    def obscured_ids_for_nodes(self, nodes: list[NodeDTO]) -> frozenset[str]:
        """
        自根向下 O(n) 计算应隐藏的节点 id 集合。

        比逐节点 ``is_obscured`` + 多次 ``vfs.get`` 更适合全局筛选等批量场景。
        """
        if self.show_all or (not self._exact and not self._patterns):
            return frozenset()
        by_parent: dict[str | None, list[NodeDTO]] = defaultdict(list)
        for node in nodes:
            by_parent[node.parent_id].append(node)
        obscured: set[str] = set()
        queue: list[tuple[NodeDTO, bool]] = [
            (child, False) for child in by_parent.get(ROOT_NODE_ID, [])
        ]
        while queue:
            node, parent_obscured = queue.pop(0)
            hidden_here = parent_obscured or (
                node.is_folder and self.folder_name_matches_hidden(node.name)
            )
            if hidden_here:
                obscured.add(node.id)
            if node.is_folder:
                for child in by_parent.get(node.id, []):
                    queue.append((child, hidden_here))
        return frozenset(obscured)

    def nearest_visible_ancestor_id(self, node_id: str, vfs: VirtualFsService) -> str:
        """
        返回 ``node_id`` 向上第一个非 obscured 的文件夹 id；若均在隐藏子树内则返回 ``root``。
        """
        if not self.is_obscured(node_id, vfs):
            return node_id
        cur: str | None = node_id
        while cur and cur != ROOT_NODE_ID:
            node = vfs.get(cur)
            if node is None or node.parent_id is None:
                return ROOT_NODE_ID
            parent_id = node.parent_id
            if not self.is_obscured(parent_id, vfs):
                return parent_id
            cur = parent_id
        return ROOT_NODE_ID


@lru_cache(maxsize=1)
def get_directory_visibility_policy() -> DirectoryVisibilityPolicy:
    """基于当前应用配置的可见性策略单例。"""
    return DirectoryVisibilityPolicy(get_app_settings())


def reload_directory_visibility_policy() -> DirectoryVisibilityPolicy:
    """重新加载配置并刷新策略（测试用）。"""
    from fx.settings import reload_app_settings

    reload_app_settings()
    get_directory_visibility_policy.cache_clear()
    return get_directory_visibility_policy()


__all__ = [
    "DirectoryVisibilityPolicy",
    "get_directory_visibility_policy",
    "reload_directory_visibility_policy",
]
