"""地图标注、读图、出图与上下文抓取端口。"""

from __future__ import annotations

from typing import Any, Protocol

from fx.core.vfs.service import VirtualFsService
from fx.domain.dtos import NodeDTO
from fx.features.map.domain.annotations import AnnotationDocument
from fx.features.map.domain.context import ContextBundle
from fx.features.map.domain.document import MapDocument


class MapPort(Protocol):
    """地图读写与导出能力。"""

    def read_map_bytes(self, data: bytes, **kwargs: Any) -> MapDocument: ...

    def load_annotations(self, vfs: VirtualFsService, node: NodeDTO, raw_bytes: bytes) -> AnnotationDocument: ...

    def read_sidecar(self, vfs: VirtualFsService, ovobj: NodeDTO) -> AnnotationDocument: ...

    def write_sidecar(
        self,
        vfs: VirtualFsService,
        ovobj: NodeDTO,
        annotations: AnnotationDocument,
    ) -> NodeDTO: ...

    def read_annotations_from_kml(self, kml_bytes: bytes) -> AnnotationDocument: ...

    def merge_annotations_into_kml(self, kml_bytes: bytes, annotations: AnnotationDocument) -> bytes: ...

    def visible_nodes(self, nodes: list[NodeDTO]) -> list[NodeDTO]: ...

    def fetch_context(self, bounds: tuple[float, float, float, float], **kwargs: Any) -> ContextBundle: ...

    def render_image(self, document: MapDocument | None, context: ContextBundle | None, options: Any, **kwargs: Any) -> Any: ...

    def export_dxf(self, document: MapDocument, target: Any, **kwargs: Any) -> Any: ...
