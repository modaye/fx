"""把地图标注旁路接到 VFS 钩子上。"""

from __future__ import annotations

from typing import Any

from fx.core.vfs.sidecar_hooks import set_sidecar_hooks
from fx.domain.dtos import NodeDTO
from fx.features.map.infrastructure.map_annotations.sidecar import (
    clone_sidecar_for,
    delete_sidecar_for,
    is_annotation_sidecar,
    relocate_sidecar_for,
    relink_cloned_sidecars,
)

_OWNER_SIDECAR_KEY = "fx_annotation_sidecar_id"


class MapSidecarHooks:
    """地图 Feature 提供的旁路同步。"""

    def after_rename(self, vfs: Any, node_id: str) -> None:
        relocate_sidecar_for(vfs, node_id)

    def after_move(self, vfs: Any, node_id: str) -> None:
        relocate_sidecar_for(vfs, node_id)

    def before_delete(self, vfs: Any, node_id: str) -> None:
        delete_sidecar_for(vfs, node_id)

    def prepare_clone_extra(self, extra: dict[str, Any]) -> dict[str, Any]:
        cleaned = dict(extra)
        cleaned.pop(_OWNER_SIDECAR_KEY, None)
        return cleaned

    def after_clone_file(self, vfs: Any, source_id: str, cloned_id: str) -> None:
        source = vfs.get(source_id)
        if is_annotation_sidecar(source):
            return
        clone_sidecar_for(vfs, source_id, cloned_id)

    def is_hidden_sidecar(self, node: NodeDTO | None) -> bool:
        return is_annotation_sidecar(node)

    def relink_cloned_folder(self, vfs: Any, folder_id: str) -> None:
        relink_cloned_sidecars(vfs, folder_id)


def register_map_sidecar_hooks() -> None:
    """登记地图旁路钩子。可重复调用。"""
    set_sidecar_hooks(MapSidecarHooks())
