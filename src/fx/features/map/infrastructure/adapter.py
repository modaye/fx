"""地图 Port 的基础设施 Adapter。"""

from __future__ import annotations

from typing import Any

from fx.core.vfs.service import VirtualFsService
from fx.domain.dtos import NodeDTO
from fx.features.map.domain.annotations import AnnotationDocument
from fx.features.map.infrastructure.map_export.renderer import render_map_image
from fx.features.map.infrastructure.map_annotations.kml_store import (
    merge_annotations_into_kml,
    read_annotations_from_kml,
)
from fx.features.map.infrastructure.map_annotations.sidecar import (
    load_annotations_for_map,
    read_sidecar_annotations,
    visible_nodes,
    write_sidecar_annotations,
)
from fx.features.map.infrastructure.map_context.overpass import fetch_context
from fx.features.map.infrastructure.ovital.dxf_export import export_document_to_dxf
from fx.features.map.infrastructure.ovital.reader import read_ovital_bytes


class MapAdapter:
    """把现有地图基础设施接到 :class:`MapPort`。"""

    def read_map_bytes(self, data: bytes, **kwargs: Any) -> Any:
        return read_ovital_bytes(data, **kwargs)

    def load_annotations(self, vfs: VirtualFsService, node: NodeDTO, raw_bytes: bytes) -> AnnotationDocument:
        return load_annotations_for_map(vfs, node, raw_bytes)

    def read_sidecar(self, vfs: VirtualFsService, ovobj: NodeDTO) -> AnnotationDocument:
        return read_sidecar_annotations(vfs, ovobj)

    def write_sidecar(
        self,
        vfs: VirtualFsService,
        ovobj: NodeDTO,
        annotations: AnnotationDocument,
    ) -> NodeDTO:
        return write_sidecar_annotations(vfs, ovobj, annotations)

    def read_annotations_from_kml(self, kml_bytes: bytes) -> AnnotationDocument:
        return read_annotations_from_kml(kml_bytes)

    def merge_annotations_into_kml(self, kml_bytes: bytes, annotations: AnnotationDocument) -> bytes:
        return merge_annotations_into_kml(kml_bytes, annotations)

    def visible_nodes(self, nodes: list[NodeDTO]) -> list[NodeDTO]:
        return visible_nodes(nodes)

    def fetch_context(self, bounds: tuple[float, float, float, float], **kwargs: Any) -> Any:
        return fetch_context(bounds, **kwargs)

    def render_image(self, document: Any, context: Any, options: Any, **kwargs: Any) -> Any:
        return render_map_image(document, context, options, **kwargs)

    def export_dxf(self, document: Any, target: Any, **kwargs: Any) -> Any:
        return export_document_to_dxf(document, target, **kwargs)
