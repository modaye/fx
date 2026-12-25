"""地图 Application API。

界面、Worker 和出图页从这里进入用例、Domain 模型和稳定 DTO。
纯几何函数从 Domain 转出。仅界面绘制用的 renderer 细节改由 Presentation 入口提供。
"""

from __future__ import annotations

from typing import Any

from fx.features.map.application.ports.map import MapPort
from fx.features.map.application.use_cases.map import (
    ExportMap,
    FetchContext,
    ReadMap,
    ReadWriteAnnotations,
)
from fx.features.map.domain.annotations import (
    AnchorCorner,
    AnnotationDocument,
    LineAnnotation,
    PinAnnotation,
    SymbolDefinition,
    TextBoxAnnotation,
    new_annotation_id,
)
from fx.features.map.domain.context import ContextBundle
from fx.features.map.domain.curves import smooth_curve
from fx.features.map.domain.document import GeometryKind, MapDocument, MapFeature, SourceCrs
from fx.features.map.domain.errors import OvitalMapError
from fx.features.map.domain.geodesy import format_distance_m, path_length_m
from fx.features.map.domain.projection import (
    TILE_PIXELS,
    MapCamera,
    WebMercatorProjector,
    corridor_rotation,
    covering_tiles,
    gcj02_mercator_to_wgs84_mercator,
    lonlat_bounds_to_wgs84,
    mercator_to_lonlat,
    tile_mercator_bounds,
    zoom_for_scale,
)
from fx.features.map.drawing.map_renderer import ExportOptions, ExportResult, ImageFormat

OVITAL_SUFFIXES: tuple[str, ...] = (".ovkml", ".kml", ".ovobj")
OVITAL_SUFFIX_SET = frozenset(OVITAL_SUFFIXES)
OVITAL_MIME_TYPES = frozenset(
    {
        "application/vnd.google-earth.kml+xml",
        "application/vnd.ovital.ovkml",
        "application/vnd.ovital.ovobj",
    }
)


def _port() -> MapPort:
    from fx.features.map.composition import map_port

    return map_port()


def read_ovital_bytes(data: bytes, **kwargs: Any) -> MapDocument:
    """读取一份奥维地图字节。"""
    return ReadMap(_port()).execute(data, **kwargs)


def load_annotations_for_map(vfs: Any, node: Any, raw_bytes: bytes) -> AnnotationDocument:
    """打开地图时读标注。"""
    return ReadWriteAnnotations(_port()).load_for_map(vfs, node, raw_bytes)


def read_sidecar_annotations(vfs: Any, ovobj: Any) -> AnnotationDocument:
    """读 ``.ovobj`` 的旁路标注。"""
    return ReadWriteAnnotations(_port()).read_sidecar(vfs, ovobj)


def write_sidecar_annotations(vfs: Any, ovobj: Any, annotations: AnnotationDocument) -> Any:
    """把标注写入旁路 KML。"""
    return ReadWriteAnnotations(_port()).write_sidecar(vfs, ovobj, annotations)


def read_annotations_from_kml(kml_bytes: bytes) -> AnnotationDocument:
    """从 KML 字节读出标注文档。"""
    return ReadWriteAnnotations(_port()).read_kml(kml_bytes)


def merge_annotations_into_kml(kml_bytes: bytes, annotations: AnnotationDocument) -> bytes:
    """把标注合并进原始 KML。"""
    return ReadWriteAnnotations(_port()).merge_kml(kml_bytes, annotations)


def visible_nodes(nodes: list[Any]) -> list[Any]:
    """过滤掉地图标注旁路节点。"""
    return ReadWriteAnnotations(_port()).visible_nodes(nodes)


def fetch_context(bounds: tuple[float, float, float, float], **kwargs: Any) -> ContextBundle:
    """按范围抓取周边要素。"""
    return FetchContext(_port()).execute(bounds, **kwargs)


def render_map_image(
    document: MapDocument | None,
    context: ContextBundle | None,
    options: ExportOptions,
    **kwargs: Any,
) -> ExportResult:
    """渲染一张出图。"""
    return ExportMap(_port()).render(document, context, options, **kwargs)


def export_document_to_dxf(document: MapDocument, target: Any, **kwargs: Any) -> Any:
    """把地图文档导出为 DXF。"""
    return ExportMap(_port()).export_dxf(document, target, **kwargs)


__all__ = [
    "AnchorCorner",
    "AnnotationDocument",
    "ContextBundle",
    "ExportOptions",
    "ExportResult",
    "GeometryKind",
    "ImageFormat",
    "LineAnnotation",
    "MapCamera",
    "MapDocument",
    "MapFeature",
    "OVITAL_MIME_TYPES",
    "OVITAL_SUFFIX_SET",
    "OvitalMapError",
    "PinAnnotation",
    "SourceCrs",
    "SymbolDefinition",
    "TILE_PIXELS",
    "TextBoxAnnotation",
    "WebMercatorProjector",
    "corridor_rotation",
    "covering_tiles",
    "export_document_to_dxf",
    "fetch_context",
    "format_distance_m",
    "gcj02_mercator_to_wgs84_mercator",
    "load_annotations_for_map",
    "lonlat_bounds_to_wgs84",
    "merge_annotations_into_kml",
    "mercator_to_lonlat",
    "new_annotation_id",
    "path_length_m",
    "read_annotations_from_kml",
    "read_ovital_bytes",
    "read_sidecar_annotations",
    "render_map_image",
    "smooth_curve",
    "tile_mercator_bounds",
    "visible_nodes",
    "write_sidecar_annotations",
    "zoom_for_scale",
]
