"""引用目录在树模型里的行缓存。

真实节点仍然只有一个父目录。引用目录下的行用「引用目录 id + 目标节点 id」单独计数，
这样同一个文件可以同时出现在原位置和引用目录里。
"""

from __future__ import annotations

from collections.abc import Callable, Collection

from fx.domain.dtos import NodeDTO
from fx.domain.reference_directory import ReferenceDirSpec, spec_from_extra
from fx.services.reference_directory import ReferenceDirectoryService
from fx.services.reference_live_table import live_tables
from fx.core.vfs.service import VirtualFsService


class ReferenceProjection:
    """缓存引用目录的顶层匹配，以及已经展开过的只读子树。"""

    def __init__(
        self,
        vfs_getter: Callable[[], VirtualFsService],
        filter_nodes: Callable[[list[NodeDTO]], list[NodeDTO]],
    ) -> None:
        self._vfs = vfs_getter
        self._filter = filter_nodes
        self._top: dict[str, tuple[tuple, list[str]]] = {}
        self._top_override: dict[str, list[str]] = {}
        self._nested: dict[tuple[str, str], list[str]] = {}
        self._nested_override: dict[tuple[str, str], list[str]] = {}
        self._anchors: list[tuple[str, ReferenceDirSpec]] | None = None

    def clear(self) -> None:
        """工作空间切换或整树重建时丢掉全部投影缓存。"""
        self._top.clear()
        self._top_override.clear()
        self._nested.clear()
        self._nested_override.clear()
        self._anchors = None

    def forget_ids(self, node_ids: Collection[str]) -> None:
        """节点删除后，去掉以它们为根或为行的投影缓存。"""
        gone = set(node_ids)
        for node_id in gone:
            self._top.pop(node_id, None)
            self._top_override.pop(node_id, None)
        self._nested = {
            key: ids for key, ids in self._nested.items() if key[0] not in gone and key[1] not in gone
        }
        self._nested_override = {
            key: ids
            for key, ids in self._nested_override.items()
            if key[0] not in gone and key[1] not in gone
        }
        self._anchors = None

    def note_registry_dirty(self) -> None:
        """新建、删除或改了 extra 后，引用目录名单可能变了。"""
        self._anchors = None

    def is_anchor(self, node_id: str) -> bool:
        node = self._vfs().get(node_id)
        return node is not None and spec_from_extra(node.extra) is not None

    def top_ids(self, anchor_id: str) -> list[str]:
        """引用目录当前匹配到的目标 id，顺序与表格一致。"""
        if anchor_id in self._top_override:
            return self._top_override[anchor_id]
        spec = self._spec(anchor_id)
        if spec is None:
            return []
        signature = self._signature(spec)
        cached = self._top.get(anchor_id)
        if cached is not None and cached[0] == signature:
            return cached[1]
        ids = [node.id for node in ReferenceDirectoryService(self._vfs()).matches(spec)]
        self._top[anchor_id] = (signature, ids)
        return ids

    def cached_top(self, anchor_id: str) -> list[str]:
        """视图上一次看到的顶层 id；还没展开过就是空列表，不会重新读表。"""
        if anchor_id in self._top_override:
            return list(self._top_override[anchor_id])
        cached = self._top.get(anchor_id)
        return list(cached[1]) if cached is not None else []

    def invalidate_top(self, anchor_id: str) -> list[str]:
        """清掉顶层缓存（含其下已展开的子树），返回清掉之前的 id。"""
        previous = self.cached_top(anchor_id)
        self._top.pop(anchor_id, None)
        self._top_override.pop(anchor_id, None)
        self._nested = {key: ids for key, ids in self._nested.items() if key[0] != anchor_id}
        self._nested_override = {
            key: ids for key, ids in self._nested_override.items() if key[0] != anchor_id
        }
        return previous

    def set_top_override(self, anchor_id: str, ids: list[str] | None) -> None:
        """行插入/删除通知期间，让 ``rowCount`` 看到过渡中的列表。"""
        if ids is None:
            self._top_override.pop(anchor_id, None)
            return
        self._top_override[anchor_id] = list(ids)

    def nested_ids(self, anchor_id: str, target_id: str) -> list[str]:
        """投影中某个文件夹的直接子项。文件没有子项。"""
        key = (anchor_id, target_id)
        if key in self._nested_override:
            return self._nested_override[key]
        cached = self._nested.get(key)
        if cached is not None:
            return cached
        ids = self._load_nested(target_id)
        self._nested[key] = ids
        return ids

    def peek_nested(self, anchor_id: str, target_id: str) -> list[str] | None:
        """尚未展开过则返回 ``None``，避免为了刷新去强制列出子树。"""
        key = (anchor_id, target_id)
        if key in self._nested_override:
            return list(self._nested_override[key])
        cached = self._nested.get(key)
        return list(cached) if cached is not None else None

    def invalidate_nested(self, anchor_id: str, target_id: str) -> list[str] | None:
        key = (anchor_id, target_id)
        previous = self.peek_nested(anchor_id, target_id)
        self._nested.pop(key, None)
        self._nested_override.pop(key, None)
        return previous

    def set_nested_override(self, anchor_id: str, target_id: str, ids: list[str] | None) -> None:
        key = (anchor_id, target_id)
        if ids is None:
            self._nested_override.pop(key, None)
            return
        self._nested_override[key] = list(ids)

    def preview_top(self, anchor_id: str) -> list[str]:
        """重新匹配并写入缓存。若此时有 override，``top_ids`` 仍返回 override。"""
        spec = self._spec(anchor_id)
        ids = [] if spec is None else [node.id for node in ReferenceDirectoryService(self._vfs()).matches(spec)]
        signature = self._signature(spec) if spec is not None else ()
        self._top[anchor_id] = (signature, ids)
        self._nested = {key: values for key, values in self._nested.items() if key[0] != anchor_id}
        self._nested_override = {
            key: values for key, values in self._nested_override.items() if key[0] != anchor_id
        }
        return ids

    def preview_nested(self, anchor_id: str, target_id: str) -> list[str]:
        """重新列出真实子项并写入缓存。override 存在时 ``nested_ids`` 仍返回 override。"""
        ids = self._load_nested(target_id)
        self._nested[(anchor_id, target_id)] = ids
        return ids

    def anchors_for_table(self, table_node_id: str) -> list[str]:
        return [node_id for node_id, spec in self._anchor_specs() if spec.table_node_id == table_node_id]

    def anchors_for_source(self, folder_id: str) -> list[str]:
        return [node_id for node_id, spec in self._anchor_specs() if spec.source_folder_id == folder_id]

    def nested_targets(self, folder_id: str) -> list[tuple[str, str]]:
        """已经展开过、且正在显示 ``folder_id`` 的投影位置。"""
        keys = set(self._nested) | set(self._nested_override)
        return [(anchor, target) for anchor, target in keys if target == folder_id]

    def shown_links(self, node_id: str) -> list[tuple[str, str]]:
        """当前缓存里，哪些投影行对应这个真实节点。返回 ``(anchor_id, target_id)``。"""
        found: list[tuple[str, str]] = []
        seen: set[tuple[str, str]] = set()
        for anchor_id, (_signature, ids) in self._top.items():
            current = self._top_override.get(anchor_id, ids)
            if node_id in current:
                item = (anchor_id, node_id)
                if item not in seen:
                    found.append(item)
                    seen.add(item)
        for (anchor_id, _parent_id), ids in list(self._nested.items()):
            current = self._nested_override.get((anchor_id, _parent_id), ids)
            if node_id in current:
                item = (anchor_id, node_id)
                if item not in seen:
                    found.append(item)
                    seen.add(item)
        return found

    def _spec(self, anchor_id: str):
        node = self._vfs().get(anchor_id)
        if node is None:
            return None
        return spec_from_extra(node.extra)

    def _signature(self, spec) -> tuple:
        live = live_tables().values(spec.table_node_id, spec.sheet_name, spec.column)
        table = self._vfs().get(spec.table_node_id)
        table_sig = (
            table.updated_at.isoformat() if table is not None else "",
            table.size_bytes if table is not None else None,
        )
        children = self._vfs().list_children_ordered(spec.source_folder_id)
        child_sig = tuple((child.id, child.name, child.kind.value) for child in children)
        return (
            spec.column,
            spec.sheet_name,
            spec.target_kind,
            spec.source_folder_id,
            table_sig,
            child_sig,
            live,
        )

    def _load_nested(self, target_id: str) -> list[str]:
        node = self._vfs().get(target_id)
        if node is None or not node.is_folder:
            return []
        from fx.features.map.infrastructure.map_annotations.sidecar import visible_nodes

        children = visible_nodes(self._filter(self._vfs().list_children_ordered(target_id)))
        return [child.id for child in children]

    def _anchor_specs(self) -> list[tuple[str, ReferenceDirSpec]]:
        if self._anchors is not None:
            return self._anchors
        found: list[tuple[str, ReferenceDirSpec]] = []
        for node in self._vfs().list_all_nodes():
            spec = spec_from_extra(node.extra)
            if spec is not None:
                found.append((node.id, spec))
        self._anchors = found
        return found


__all__ = ["ReferenceProjection"]
