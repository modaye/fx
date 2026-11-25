"""
工作空间全局筛选用的节点扁平淡存。

单次 SQL 加载全部 VFS 节点，并预计算父文件夹标签与小写名称，供名称子串筛选复用。
"""

from __future__ import annotations

from dataclasses import dataclass

from fx.domain.dtos import NodeDTO
from fx.services.directory_visibility import DirectoryVisibilityPolicy
from fx.services.virtual_fs import ROOT_NODE_ID, VirtualFsService


@dataclass(frozen=True)
class WorkspaceSearchCatalog:
    """工作空间可见节点的只读快照，供全局筛选模型持有。"""

    nodes: tuple[NodeDTO, ...]
    folder_labels: dict[str, str]
    name_lower: dict[str, str]

    @classmethod
    def build(
        cls,
        vfs: VirtualFsService,
        *,
        directory_visibility: DirectoryVisibilityPolicy | None = None,
    ) -> WorkspaceSearchCatalog:
        all_nodes = vfs.list_all_nodes()
        id_map = {n.id: n for n in all_nodes}
        obscured: frozenset[str] = (
            directory_visibility.obscured_ids_for_nodes(all_nodes)
            if directory_visibility is not None
            else frozenset()
        )
        visible = [
            n
            for n in all_nodes
            if n.id != ROOT_NODE_ID and n.id not in obscured
        ]
        labels = _folder_labels_for_nodes(visible, id_map)
        lowered = {n.id: n.name.lower() for n in visible}
        return cls(tuple(visible), labels, lowered)


def _folder_labels_for_nodes(
    nodes: list[NodeDTO],
    id_map: dict[str, NodeDTO],
) -> dict[str, str]:
    labels: dict[str, str] = {}
    for node in nodes:
        pid = node.parent_id
        if pid is None or pid == ROOT_NODE_ID:
            labels[node.id] = "工作空间"
            continue
        parent = id_map.get(pid)
        labels[node.id] = parent.name if parent is not None else ""
    return labels


__all__ = ["WorkspaceSearchCatalog"]
