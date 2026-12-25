"""地图标注读写、读图、出图与上下文抓取。"""

from __future__ import annotations

from typing import Any

from fx.core.vfs.service import VirtualFsService
from fx.domain.dtos import NodeDTO
from fx.features.map.application.ports.map import MapPort
from fx.features.map.domain.annotations import AnnotationDocument
from fx.features.map.domain.context import ContextBundle
from fx.features.map.domain.document import MapDocument


class ReadMap:
    """从字节解析地图文档。"""

    def __init__(self, port: MapPort) -> None:
        self._port = port

    def execute(self, data: bytes, **kwargs: Any) -> MapDocument:
        return self._port.read_map_bytes(data, **kwargs)


class ReadWriteAnnotations:
    """读取或写回地图标注。"""

    def __init__(self, port: MapPort) -> None:
        self._port = port

    def load_for_map(self, vfs: VirtualFsService, node: NodeDTO, raw_bytes: bytes) -> AnnotationDocument:
        return self._port.load_annotations(vfs, node, raw_bytes)

    def read_sidecar(self, vfs: VirtualFsService, ovobj: NodeDTO) -> AnnotationDocument:
        return self._port.read_sidecar(vfs, ovobj)

    def write_sidecar(
        self,
        vfs: VirtualFsService,
        ovobj: NodeDTO,
        annotations: AnnotationDocument,
    ) -> NodeDTO:
        return self._port.write_sidecar(vfs, ovobj, annotations)

    def read_kml(self, kml_bytes: bytes) -> AnnotationDocument:
        return self._port.read_annotations_from_kml(kml_bytes)

    def merge_kml(self, kml_bytes: bytes, annotations: AnnotationDocument) -> bytes:
        return self._port.merge_annotations_into_kml(kml_bytes, annotations)

    def visible_nodes(self, nodes: list[NodeDTO]) -> list[NodeDTO]:
        return self._port.visible_nodes(nodes)


class FetchContext:
    """按范围抓取周边河流、道路与村庄。"""

    def __init__(self, port: MapPort) -> None:
        self._port = port

    def execute(self, bounds: tuple[float, float, float, float], **kwargs: Any) -> ContextBundle:
        return self._port.fetch_context(bounds, **kwargs)


class ExportMap:
    """渲染出图，或把地图文档导出为 DXF。"""

    def __init__(self, port: MapPort) -> None:
        self._port = port

    def render(
        self,
        document: MapDocument | None,
        context: ContextBundle | None,
        options: Any,
        **kwargs: Any,
    ) -> Any:
        return self._port.render_image(document, context, options, **kwargs)

    def export_dxf(self, document: MapDocument, target: Any, **kwargs: Any) -> Any:
        return self._port.export_dxf(document, target, **kwargs)
