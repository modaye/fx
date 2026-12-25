"""``.ovobj`` 的标注旁路文件。

``.ovobj`` 是奥维二进制，没有公开写回规格，不能把标注写进原文件。
旁路用一份只含「施工标注」的 KML，挂在同一目录，但目录树和文件夹浏览都不显示它。

节点 ``extra`` 里用 :data:`SIDECAR_EXTRA_KEY` 标记，界面按这个标记隐藏，
不靠文件名猜测。
"""

from __future__ import annotations

from pathlib import Path
from typing import TYPE_CHECKING, Any

from fx.domain.dtos import NodeDTO
from fx.features.map.infrastructure.map_annotations.kml_store import (
    empty_annotation_kml,
    merge_annotations_into_kml,
    read_annotations_from_kml,
)
from fx.features.map.infrastructure.map_annotations.model import AnnotationDocument
from fx.core.vfs.spec import VirtualFsError

if TYPE_CHECKING:
    from fx.core.vfs.service import VirtualFsService

__all__ = [
    "SIDECAR_EXTRA_KEY",
    "SIDECAR_OWNER_KEY",
    "clone_sidecar_for",
    "delete_sidecar_for",
    "is_annotation_sidecar",
    "load_annotations_for_map",
    "read_sidecar_annotations",
    "relink_cloned_sidecars",
    "relocate_sidecar_for",
    "sidecar_file_name",
    "visible_nodes",
    "write_sidecar_annotations",
]

SIDECAR_EXTRA_KEY = "fx_annotation_sidecar"
"""节点 extra 标记：这是旁路标注文件，不进目录树。"""

SIDECAR_OWNER_KEY = "fx_annotation_owner"
"""旁路文件 extra：对应的 ``.ovobj`` 节点 id。"""

_OWNER_SIDECAR_KEY = "fx_annotation_sidecar_id"
"""``.ovobj`` 节点 extra：旁路文件节点 id。"""


def is_annotation_sidecar(node: NodeDTO | None) -> bool:
    """节点是否为隐藏的标注旁路文件。"""
    if node is None or not node.is_file:
        return False
    extra = node.extra if isinstance(node.extra, dict) else {}
    return extra.get(SIDECAR_EXTRA_KEY) is True


def sidecar_file_name(ovobj_name: str) -> str:
    """旁路文件名。前缀点号，即使隐藏失效也不容易被当成普通地图。"""
    stem = (ovobj_name or "map").strip() or "map"
    return f".{stem}.fx-annotations.kml"


def load_annotations_for_map(
    vfs: VirtualFsService,
    node: NodeDTO,
    raw_bytes: bytes,
) -> AnnotationDocument:
    """
    打开地图时读标注。

    ``.kml`` / ``.ovkml`` 从文件自身读；``.ovobj`` 从旁路 KML 读。
    其它类型返回空文档。
    """
    suffix = Path(node.name).suffix.lower()
    if suffix in {".kml", ".ovkml"}:
        return read_annotations_from_kml(raw_bytes)
    if suffix == ".ovobj":
        return read_sidecar_annotations(vfs, node)
    return AnnotationDocument()


def read_sidecar_annotations(vfs: VirtualFsService, ovobj: NodeDTO) -> AnnotationDocument:
    """读 ``.ovobj`` 的旁路标注。还没有旁路时返回空文档。"""
    sidecar = _find_sidecar(vfs, ovobj)
    if sidecar is None:
        return AnnotationDocument()
    return read_annotations_from_kml(vfs.read_file_bytes(sidecar.id))


def write_sidecar_annotations(
    vfs: VirtualFsService,
    ovobj: NodeDTO,
    annotations: AnnotationDocument,
) -> NodeDTO:
    """把标注写入旁路 KML。没有旁路时新建，并继续保持隐藏。"""
    if ovobj.parent_id is None:
        raise VirtualFsError("地图文件没有所在文件夹，不能保存标注。")
    payload = merge_annotations_into_kml(empty_annotation_kml(), annotations)
    sidecar = _find_sidecar(vfs, ovobj)
    if sidecar is None:
        sidecar = vfs.create_file(
            ovobj.parent_id,
            _unique_sidecar_name(vfs, ovobj.parent_id, sidecar_file_name(ovobj.name)),
            payload,
            extra={
                SIDECAR_EXTRA_KEY: True,
                SIDECAR_OWNER_KEY: ovobj.id,
            },
        )
        vfs.merge_node_extra(ovobj.id, {_OWNER_SIDECAR_KEY: sidecar.id})
        return sidecar
    vfs.write_file_bytes(sidecar.id, payload)
    vfs.merge_node_extra(
        sidecar.id,
        {SIDECAR_EXTRA_KEY: True, SIDECAR_OWNER_KEY: ovobj.id},
    )
    vfs.merge_node_extra(ovobj.id, {_OWNER_SIDECAR_KEY: sidecar.id})
    return sidecar


def delete_sidecar_for(vfs: VirtualFsService, node_id: str) -> None:
    """删除地图文件时一并去掉旁路。节点已经不在时什么都不做。"""
    node = vfs.get(node_id)
    if node is None or is_annotation_sidecar(node):
        return
    sidecar = _find_sidecar(vfs, node)
    if sidecar is None:
        return
    try:
        vfs.delete_subtree(sidecar.id)
    except VirtualFsError:
        return


def clone_sidecar_for(vfs: VirtualFsService, source_id: str, cloned_id: str) -> None:
    """复制 ``.ovobj`` 时把旁路一并复制，并改挂到新文件上。"""
    source = vfs.get(source_id)
    cloned = vfs.get(cloned_id)
    if source is None or cloned is None or cloned.parent_id is None:
        return
    if Path(source.name).suffix.lower() != ".ovobj":
        return
    sidecar = _find_sidecar(vfs, source)
    if sidecar is None:
        extra = cloned.extra if isinstance(cloned.extra, dict) else {}
        if extra.get(_OWNER_SIDECAR_KEY):
            vfs.merge_node_extra(cloned.id, {_OWNER_SIDECAR_KEY: ""})
        return
    payload = vfs.read_file_bytes(sidecar.id)
    copy = vfs.create_file(
        cloned.parent_id,
        _unique_sidecar_name(vfs, cloned.parent_id, sidecar_file_name(cloned.name)),
        payload,
        extra={SIDECAR_EXTRA_KEY: True, SIDECAR_OWNER_KEY: cloned.id},
    )
    vfs.merge_node_extra(cloned.id, {_OWNER_SIDECAR_KEY: copy.id})


def relink_cloned_sidecars(vfs: VirtualFsService, folder_id: str) -> None:
    """文件夹整棵复制后，把旁路重新挂到同一目录里的新 ``.ovobj`` 上。"""
    children = vfs.list_children(folder_id)
    ovobjs = [child for child in children if Path(child.name).suffix.lower() == ".ovobj"]
    sidecars = [child for child in children if is_annotation_sidecar(child)]
    for ovobj in ovobjs:
        wanted = sidecar_file_name(ovobj.name)
        match = next((item for item in sidecars if item.name == wanted), None)
        if match is None:
            owner_extra = ovobj.extra if isinstance(ovobj.extra, dict) else {}
            old_id = owner_extra.get(_OWNER_SIDECAR_KEY)
            match = next(
                (
                    item
                    for item in sidecars
                    if isinstance(item.extra, dict) and item.extra.get(SIDECAR_OWNER_KEY) == old_id
                ),
                None,
            )
        if match is None:
            continue
        vfs.merge_node_extra(match.id, {SIDECAR_EXTRA_KEY: True, SIDECAR_OWNER_KEY: ovobj.id})
        vfs.merge_node_extra(ovobj.id, {_OWNER_SIDECAR_KEY: match.id})
    for child in children:
        if child.is_folder:
            relink_cloned_sidecars(vfs, child.id)


def relocate_sidecar_for(vfs: VirtualFsService, node_id: str) -> None:
    """地图文件改名或移动后，旁路跟着改名并换到同一目录。"""
    node = vfs.get(node_id)
    if node is None or is_annotation_sidecar(node) or node.parent_id is None:
        return
    sidecar = _find_sidecar(vfs, node)
    if sidecar is None:
        return
    wanted = sidecar_file_name(node.name)
    if sidecar.parent_id != node.parent_id:
        if vfs.child_name_exists(node.parent_id, wanted, exclude_id=sidecar.id):
            wanted = vfs.suggest_unique_file_name(node.parent_id, wanted)
        if sidecar.name != wanted:
            vfs.rename(sidecar.id, wanted)
        vfs.move(sidecar.id, node.parent_id)
        return
    if sidecar.name != wanted and not vfs.child_name_exists(
        node.parent_id, wanted, exclude_id=sidecar.id
    ):
        vfs.rename(sidecar.id, wanted)


def visible_nodes(nodes: list[NodeDTO]) -> list[NodeDTO]:
    """去掉旁路标注文件。目录树、文件夹浏览和搜索共用。"""
    return [node for node in nodes if not is_annotation_sidecar(node)]


def _find_sidecar(vfs: VirtualFsService, ovobj: NodeDTO) -> NodeDTO | None:
    extra = ovobj.extra if isinstance(ovobj.extra, dict) else {}
    sidecar_id = extra.get(_OWNER_SIDECAR_KEY)
    if isinstance(sidecar_id, str) and sidecar_id:
        found = vfs.get(sidecar_id)
        if is_annotation_sidecar(found):
            return found
    if ovobj.parent_id is None:
        return None
    wanted = sidecar_file_name(ovobj.name)
    for child in vfs.list_children(ovobj.parent_id):
        if not is_annotation_sidecar(child):
            continue
        child_extra: dict[str, Any] = child.extra if isinstance(child.extra, dict) else {}
        if child_extra.get(SIDECAR_OWNER_KEY) == ovobj.id or child.name == wanted:
            return child
    return None


def _unique_sidecar_name(vfs: VirtualFsService, parent_id: str, desired: str) -> str:
    if not vfs.child_name_exists(parent_id, desired):
        return desired
    return vfs.suggest_unique_file_name(parent_id, desired)
