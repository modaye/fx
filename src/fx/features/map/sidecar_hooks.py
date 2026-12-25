"""把地图标注旁路接到 VFS 钩子上。

这里只查询旁路并给出计划，不调用会提交的 VFS 写入 API。
主节点与旁路的落库由 :class:`~fx.core.vfs.service.VirtualFsService` 在同一单元工作里完成。
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

from fx.core.vfs.sidecar_hooks import (
    SidecarClonePlan,
    SidecarFollow,
    set_sidecar_hooks,
)
from fx.domain.dtos import NodeDTO
from fx.features.map.infrastructure.map_annotations.sidecar import (
    SIDECAR_EXTRA_KEY,
    SIDECAR_OWNER_KEY,
    find_sidecar_for,
    is_annotation_sidecar,
    relink_cloned_sidecars,
    sidecar_file_name,
)

_OWNER_SIDECAR_KEY = "fx_annotation_sidecar_id"


class MapSidecarHooks:
    """地图 Feature 提供的旁路同步计划。"""

    def plan_rename(self, vfs: Any, node_id: str) -> tuple[SidecarFollow, ...]:
        """主文件已改名后，给出旁路应改成的文件名。"""
        node = vfs.get(node_id)
        sidecar = self._sidecar_of(vfs, node)
        if node is None or sidecar is None or node.parent_id is None:
            return ()
        wanted = sidecar_file_name(node.name)
        if sidecar.name == wanted:
            return ()
        if vfs.child_name_exists(node.parent_id, wanted, exclude_id=sidecar.id):
            return ()
        return (SidecarFollow(sidecar.id, name=wanted),)

    def plan_move(self, vfs: Any, node_id: str) -> tuple[SidecarFollow, ...]:
        """主文件已移动后，旁路改到同一目录，必要时先改名。"""
        node = vfs.get(node_id)
        sidecar = self._sidecar_of(vfs, node)
        if node is None or sidecar is None or node.parent_id is None:
            return ()
        wanted = sidecar_file_name(node.name)
        if sidecar.parent_id != node.parent_id:
            if vfs.child_name_exists(node.parent_id, wanted, exclude_id=sidecar.id):
                wanted = vfs.suggest_unique_file_name(node.parent_id, wanted)
            name = wanted if sidecar.name != wanted else None
            return (SidecarFollow(sidecar.id, name=name, parent_id=node.parent_id),)
        if sidecar.name != wanted and not vfs.child_name_exists(
            node.parent_id, wanted, exclude_id=sidecar.id
        ):
            return (SidecarFollow(sidecar.id, name=wanted),)
        return ()

    def plan_delete(self, vfs: Any, node_id: str) -> tuple[str, ...]:
        """删除地图文件时，把兄弟旁路并入同一删除集合。"""
        node = vfs.get(node_id)
        sidecar = self._sidecar_of(vfs, node)
        if sidecar is None:
            return ()
        return (sidecar.id,)

    def plan_clone(self, vfs: Any, source_id: str, cloned_id: str) -> SidecarClonePlan:
        """复制 ``.ovobj`` 时给出旁路副本计划；没有旁路则清掉旧指针。"""
        source = vfs.get(source_id)
        cloned = vfs.get(cloned_id)
        if source is None or cloned is None or cloned.parent_id is None:
            return SidecarClonePlan()
        if is_annotation_sidecar(source):
            return SidecarClonePlan()
        if Path(source.name).suffix.lower() != ".ovobj":
            return SidecarClonePlan()
        sidecar = find_sidecar_for(vfs, source)
        if sidecar is None:
            extra = cloned.extra if isinstance(cloned.extra, dict) else {}
            if extra.get(_OWNER_SIDECAR_KEY):
                return SidecarClonePlan(owner_extra_patch={_OWNER_SIDECAR_KEY: ""})
            return SidecarClonePlan()
        name = sidecar_file_name(cloned.name)
        if vfs.child_name_exists(cloned.parent_id, name):
            name = vfs.suggest_unique_file_name(cloned.parent_id, name)
        return SidecarClonePlan(
            source_sidecar_id=sidecar.id,
            sidecar_name=name,
            sidecar_extra={SIDECAR_EXTRA_KEY: True, SIDECAR_OWNER_KEY: cloned.id},
            owner_link_key=_OWNER_SIDECAR_KEY,
        )

    def prepare_clone_extra(self, extra: dict[str, Any]) -> dict[str, Any]:
        cleaned = dict(extra)
        cleaned.pop(_OWNER_SIDECAR_KEY, None)
        return cleaned

    def is_hidden_sidecar(self, node: NodeDTO | None) -> bool:
        return is_annotation_sidecar(node)

    def relink_cloned_folder(self, vfs: Any, folder_id: str) -> None:
        relink_cloned_sidecars(vfs, folder_id)

    def _sidecar_of(self, vfs: Any, node: NodeDTO | None) -> NodeDTO | None:
        if node is None or is_annotation_sidecar(node):
            return None
        return find_sidecar_for(vfs, node)


def register_map_sidecar_hooks() -> None:
    """登记地图旁路钩子。可重复调用。"""
    set_sidecar_hooks(MapSidecarHooks())
