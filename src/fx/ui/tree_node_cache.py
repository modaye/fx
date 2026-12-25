"""目录树的行缓存：子节点 id 顺序、行号反查、节点展示元数据与工作表虚拟子行。

视图层每问一行就回 VFS 查一次代价太高，所以这里按父节点缓存「已加载的子 id 列表」，
并在加载某父级子列表时一次性写入各子节点的展示元数据与子项计数猜测。
隐藏目录策略（:class:`~fx.services.directory_visibility.DirectoryVisibilityPolicy`）也在这里统一过滤，
保证行号、计数与工作表判定看到的是同一份视图。
"""

from __future__ import annotations

from collections import deque
from collections.abc import Collection
from dataclasses import dataclass
from typing import Any

from fx.domain.dtos import NodeDTO
from fx.services.directory_visibility import DirectoryVisibilityPolicy
from fx.services.excel_metadata import is_workbook_node, visible_sheet_names
from fx.core.vfs.service import VirtualFsService


@dataclass(frozen=True, slots=True)
class TreeNodeMeta:
    """目录树行展示用元数据；在加载父级子列表时一次性写入，避免 ``data``/``hasChildren`` 逐行 ``vfs.get``。"""

    name: str
    kind: str
    mime_type: str | None
    extra: dict[str, Any]
    parent_id: str | None


def meta_from_node(node: NodeDTO) -> TreeNodeMeta:
    return TreeNodeMeta(
        name=node.name,
        kind=node.kind.value,
        mime_type=node.mime_type,
        extra=dict(node.extra),
        parent_id=node.parent_id,
    )


class TreeNodeCache:
    """按父节点缓存子 id 列表、行号反查表、节点元数据与子项计数猜测。"""

    def __init__(
        self,
        vfs: VirtualFsService,
        visibility: DirectoryVisibilityPolicy | None = None,
    ) -> None:
        self._vfs = vfs
        self._visibility = visibility
        self._children: dict[str, list[str]] = {}
        self._rows: dict[str, dict[str, int]] = {}
        self._meta: dict[str, TreeNodeMeta] = {}
        self._child_count_hint: dict[str, int] = {}
        self._sheets: dict[str, list[str]] = {}

    def use_vfs(self, vfs: VirtualFsService) -> None:
        """切换工作空间数据源：旧缓存全部作废。"""
        self._vfs = vfs
        self.clear()

    def update_visibility(self, policy: DirectoryVisibilityPolicy | None) -> bool:
        """更新目录隐藏策略；返回是否发生变化（变化时调用方需重建视图）。"""
        if policy is self._visibility:
            return False
        self._visibility = policy
        return True

    def filter_nodes(self, nodes: list[NodeDTO]) -> list[NodeDTO]:
        from fx.features.map.infrastructure.map_annotations.sidecar import visible_nodes

        nodes = visible_nodes(nodes)
        if self._visibility is None:
            return nodes
        return self._visibility.filter_nodes(nodes, self._vfs)

    def children_of(self, parent_id: str) -> list[str]:
        """某父节点在 VFS 中的真实子节点 id 列表（不含 Excel 虚拟 sheet），未缓存时加载。"""
        cached = self._children.get(parent_id)
        if cached is not None:
            return cached
        nodes = self._vfs.list_children_ordered(parent_id)
        return self._apply_loaded(parent_id, nodes=nodes)

    def reload_children(self, parent_id: str) -> list[str]:
        """重新读取并写入某父级的子列表缓存。"""
        nodes = self._vfs.list_children_ordered(parent_id)
        return self._apply_loaded(parent_id, nodes=nodes)

    def peek_children(self, parent_id: str) -> list[str] | None:
        """已缓存的子 id 列表；未加载过返回 ``None``（视图尚未展开该节点）。"""
        return self._children.get(parent_id)

    def assign_children(self, parent_id: str, kids: list[str]) -> None:
        self._children[parent_id] = kids
        self._rows[parent_id] = {nid: i for i, nid in enumerate(kids)}

    def forget_children(self, parent_id: str) -> None:
        self._children.pop(parent_id, None)
        self._rows.pop(parent_id, None)

    def row_of_child(self, parent_id: str, child_id: str) -> int | None:
        cached = self._rows.get(parent_id)
        if cached is not None:
            row = cached.get(child_id)
            if row is not None:
                return row
        self.children_of(parent_id)
        by_id = self._rows.get(parent_id)
        if by_id is None:
            return None
        return by_id.get(child_id)

    def has_child_rows(self, folder_id: str) -> bool:
        """该目录是否有可见子项；未加载过则用计数猜测，避免为每个子目录单独 ``list_children``。"""
        cached = self._children.get(folder_id)
        if cached is not None:
            return len(cached) > 0
        if self._visibility is not None and not self._visibility.show_all:
            visible = self.filter_nodes(self._vfs.list_children_ordered(folder_id))
            self._child_count_hint[folder_id] = len(visible)
            return len(visible) > 0
        hint = self._child_count_hint.get(folder_id)
        if hint is not None:
            return hint > 0
        has = self._vfs.folder_has_children(folder_id)
        self._child_count_hint[folder_id] = 1 if has else 0
        return has

    def metadata(self, node_id: str) -> TreeNodeMeta | None:
        hit = self._meta.get(node_id)
        if hit is not None:
            return hit
        node = self._vfs.get(node_id)
        if node is None:
            return None
        hit = meta_from_node(node)
        self._meta[node_id] = hit
        return hit

    def remember_metadata(self, node: NodeDTO) -> None:
        """写入节点元数据；目录节点同时作废其子项计数猜测。"""
        self._meta[node.id] = meta_from_node(node)
        if node.is_folder:
            self._child_count_hint.pop(node.id, None)

    def drop_metadata(self, node_id: str) -> None:
        self._meta.pop(node_id, None)

    def drop_workbook_sheets(self, workbook_id: str) -> None:
        self._sheets.pop(workbook_id, None)

    def sheets_of(self, workbook_id: str) -> list[str]:
        """工作簿下可见工作表名（懒读字节，读失败按空列表）。"""
        if workbook_id in self._sheets:
            return self._sheets[workbook_id]
        node = self._vfs.get(workbook_id)
        if node is None or not is_workbook_node(node):
            self._sheets[workbook_id] = []
            return []
        try:
            data = self._vfs.read_file_bytes(workbook_id)
            names = visible_sheet_names(node, data)
        except Exception:
            names = []
        self._sheets[workbook_id] = names
        return names

    def drop_subtree_keys(self, subtree_ids: Collection[str]) -> None:
        """从各缓存中移除子树节点，避免已删父 id 仍命中旧缓存。"""
        for nid in subtree_ids:
            self._children.pop(nid, None)
            self._rows.pop(nid, None)
            self._meta.pop(nid, None)
            self._child_count_hint.pop(nid, None)
            self._sheets.pop(nid, None)

    def subtree_cached_ids(self, root_id: str) -> frozenset[str]:
        """根据当前缓存收集旧子树 id，用于 VFS 已删除后仍能完整清理索引载荷。"""
        out: set[str] = set()
        dq: deque[str] = deque([root_id])
        while dq:
            nid = dq.popleft()
            if nid in out:
                continue
            out.add(nid)
            dq.extend(self._children.get(nid, []))
        return frozenset(out)

    def clear(self) -> None:
        self._children.clear()
        self._rows.clear()
        self._meta.clear()
        self._child_count_hint.clear()
        self._sheets.clear()

    def _apply_loaded(self, parent_id: str, *, nodes: list[NodeDTO]) -> list[str]:
        """把已读取的子节点列表写入缓存，并预取各目录的子项计数猜测。"""
        nodes = self.filter_nodes(nodes)
        kids = [n.id for n in nodes]
        self.assign_children(parent_id, kids)
        folder_ids: list[str] = []
        for n in nodes:
            self._meta[n.id] = meta_from_node(n)
            if n.is_folder:
                folder_ids.append(n.id)
        if folder_ids:
            if self._visibility is not None and not self._visibility.show_all:
                for fid in folder_ids:
                    sub = self.filter_nodes(self._vfs.list_children_ordered(fid))
                    self._child_count_hint[fid] = len(sub)
            else:
                counts = self._vfs.child_counts_for_parents(folder_ids)
                for fid in folder_ids:
                    self._child_count_hint[fid] = counts.get(fid, 0)
        return kids


__all__ = ["TreeNodeCache", "TreeNodeMeta", "meta_from_node"]
