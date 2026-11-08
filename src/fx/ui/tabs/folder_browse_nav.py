"""文件夹浏览的路径解析：面包屑路径、Tab 标题与「上一级」目标。

隐藏目录（``DirectoryVisibilityPolicy``）在非「显示全部」模式下不出现在面包屑中，
「上一级」也会跳过被隐藏的父目录。
"""

from __future__ import annotations

from fx.services.directory_visibility import DirectoryVisibilityPolicy
from fx.services.virtual_fs import ROOT_NODE_ID, VirtualFsService

__all__ = ["folder_tab_title", "path_segments", "visible_parent_id"]


def folder_tab_title(folder_id: str, vfs: VirtualFsService) -> str:
    """Tab 标题：根节点显示「工作空间」，其余用节点名（缺失时退回 id）。"""
    if folder_id == ROOT_NODE_ID:
        return "工作空间"
    n = vfs.get(folder_id)
    return n.name if n is not None else folder_id


def path_segments(
    folder_id: str,
    vfs: VirtualFsService,
    visibility: DirectoryVisibilityPolicy | None,
) -> list[tuple[str, str]]:
    """自根到当前 (标题, 节点 id)；隐藏路径段在非调试模式下不展示。"""
    chain: list[tuple[str, str]] = []
    cur: str | None = folder_id
    while cur:
        n = vfs.get(cur)
        if n is None:
            break
        chain.append((n.name if cur != ROOT_NODE_ID else "工作空间", cur))
        cur = n.parent_id
    chain.reverse()
    if visibility is None or visibility.show_all:
        return chain
    return [(title, nid) for title, nid in chain if not visibility.is_obscured(nid, vfs)]


def visible_parent_id(
    folder_id: str,
    vfs: VirtualFsService,
    visibility: DirectoryVisibilityPolicy | None,
) -> str | None:
    """
    上一级可见文件夹；根之上为 None。

    必须从父节点开始查找。当前目录本身可见时，
    ``nearest_visible_ancestor_id`` 会返回当前 id，若直接传入当前目录，
    「上一级」会把目标设成自己，点击后看起来没有任何动作。
    """
    n = vfs.get(folder_id)
    if n is None or n.parent_id is None:
        return None
    if visibility is None or visibility.show_all:
        return n.parent_id
    return visibility.nearest_visible_ancestor_id(n.parent_id, vfs)
