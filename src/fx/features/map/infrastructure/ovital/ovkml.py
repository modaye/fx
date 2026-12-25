"""读取奥维导出的 KML（``.ovkml`` / ``.kml``）。

奥维的 ``.ovkml`` 是带 ``OvCoordType`` 的 KML 2.2。这里只记下坐标系，
经纬度原样放进模型；画布再用 pyproj / xyconvert 纠偏并投到 Web 墨卡托。

``施工标注`` 文件夹不进项目对象。图钉、折线和说明框由标注层读取，
避免地图页把同一份几何既当线路又当标注画两遍。
"""

from __future__ import annotations

import xml.etree.ElementTree as ET
from pathlib import Path
from xml.etree.ElementTree import Element

from fx.features.map.infrastructure.map_annotations.kml_store import is_owned_annotation_folder
from fx.features.map.infrastructure.ovital.errors import OvitalDecodeError, OvitalFormatError
from fx.features.map.infrastructure.ovital.model import (
    FeatureStyle,
    GeometryKind,
    MapDocument,
    MapFeature,
    MapPart,
)
from fx.features.map.infrastructure.ovital.projection import describe_crs, parse_source_crs

__all__ = ["read_ovkml_bytes"]

_GEOMETRY_TAGS = frozenset({"Point", "LineString", "LinearRing", "Polygon", "MultiGeometry"})
_BOUNDARY_TAGS = frozenset({"outerBoundaryIs", "innerBoundaryIs"})
_KML_OPAQUE = 255.0


def read_ovkml_bytes(data: bytes, *, name: str = "") -> MapDocument:
    """把 KML 字节解析成地图文档。结构损坏或没有几何时抛出读取错误。"""
    payload = _strip_bom(data).strip()
    if not payload.startswith(b"<") and not payload.startswith(b"<?xml"):
        raise OvitalFormatError("这不是 KML 文件，无法预览。")
    try:
        root = ET.fromstring(payload)
    except ET.ParseError as exc:
        raise OvitalFormatError("KML 内容无法解析，文件可能已损坏。") from exc

    title = _document_name(root) or Path(name).stem or "未命名地图"
    features: list[MapFeature] = []
    coord_types: set[str] = set()
    skipped_annotations = [False]
    _walk(root, [], features, coord_types, skipped_annotations)
    if not features and not skipped_annotations[0]:
        raise OvitalDecodeError("文件里没有可显示的点或线。")
    source_crs = parse_source_crs(coord_types)
    return MapDocument(
        name=title,
        source_format="ovkml",
        coordinate_note=describe_crs(source_crs, coord_types),
        features=tuple(features),
        source_crs=source_crs,
    )


def _strip_bom(data: bytes) -> bytes:
    """去掉 UTF-8 BOM，避免解析器把声明当成非法标签。"""
    if data.startswith(b"\xef\xbb\xbf"):
        return data[3:]
    return data


def _document_name(root: Element) -> str:
    """取 ``Document/name``。没有时返回空串，由调用方改用文件名。"""
    for element in root.iter():
        if _local(element.tag) == "Document":
            return _direct_text(element, "name")
    return ""


def _walk(
    element: Element,
    folders: list[str],
    features: list[MapFeature],
    coord_types: set[str],
    skipped_annotations: list[bool],
) -> None:
    """
    按文件夹层级收集地物。只向下进入文件夹和文档，不把样式当成几何。

    「施工标注」由标注层单独读写。这里跳过，避免同一条线和同一枚图钉再当成项目对象画一遍。
    """
    for child in element:
        tag = _local(child.tag)
        if tag == "Folder":
            title = _direct_text(child, "name") or "未命名文件夹"
            if is_owned_annotation_folder(child):
                skipped_annotations[0] = True
                continue
            folders.append(title)
            _walk(child, folders, features, coord_types, skipped_annotations)
            folders.pop()
        elif tag in {"Document", "kml"}:
            _walk(child, folders, features, coord_types, skipped_annotations)
        elif tag == "Placemark":
            feature = _read_placemark(child, folders, len(features))
            if feature is None:
                continue
            features.append(feature)
            note = _direct_text(child, "OvCoordType")
            if note:
                coord_types.add(note)


def _read_placemark(element: Element, folders: list[str], index: int) -> MapFeature | None:
    """
    读一个地标。没有有效顶点时返回 ``None``，让空样式块不进预览。

    奥维会给线路首点额外写一条 ``<OvAttr><OvIgnore>1</OvIgnore></OvAttr>`` 的辅助点标，
    用来在奥维里画线但不显示点。这类地标必须跳过，否则会出现和线路首点重合的重复条目。
    """
    if _is_hidden_by_ovital(element):
        return None
    parts = _collect_parts(element)
    if not parts:
        return None
    label = _direct_text(element, "name") or "未命名"
    return MapFeature(
        id=f"ovkml-{index:04d}",
        name=label,
        folder=" / ".join(folders),
        parts=tuple(parts),
        style=_read_style(element),
        description=_direct_text(element, "description"),
    )


def _is_hidden_by_ovital(element: Element) -> bool:
    """``OvAttr/OvIgnore`` 为真时表示奥维自己隐藏这个对象。"""
    for child in element:
        if _local(child.tag) != "OvAttr":
            continue
        for flag in child:
            if _local(flag.tag) == "OvIgnore" and (flag.text or "").strip() not in {"", "0"}:
                return True
    return False


def _read_style(element: Element) -> FeatureStyle | None:
    """
    读 ``Style/LineStyle`` 里的颜色和线宽。

    奥维导出的样式一律内联，没有 ``styleUrl`` 和 ``<Style id=...>``，
    因此不需要做样式表解析。点标记只有 ``IconStyle``，没有线条样式时返回 ``None``。
    """
    for child in element:
        if _local(child.tag) != "Style":
            continue
        for style in child:
            if _local(style.tag) != "LineStyle":
                continue
            color = _kml_color(_direct_text(style, "color"))
            width = _kml_width(_direct_text(style, "width"))
            if color is None and width is None:
                return None
            hex_color, opacity = color if color is not None else (None, 1.0)
            return FeatureStyle(color=hex_color, opacity=opacity, width=width)
    return None


def _kml_color(text: str) -> tuple[str, float] | None:
    """把 KML 的 ``aabbggrr`` 十六进制转成 ``(#rrggbb, 不透明度)``。"""
    compact = text.strip().lstrip("#")
    if len(compact) != 8:
        return None
    try:
        alpha = int(compact[0:2], 16)
        blue = int(compact[2:4], 16)
        green = int(compact[4:6], 16)
        red = int(compact[6:8], 16)
    except ValueError:
        return None
    return f"#{red:02x}{green:02x}{blue:02x}", alpha / _KML_OPAQUE


def _kml_width(text: str) -> float | None:
    """线宽是像素值。0 在奥维里表示“按默认”，当作没有声明。"""
    try:
        value = float(text.strip())
    except ValueError:
        return None
    return value if value > 0 else None


def _collect_parts(element: Element) -> list[MapPart]:
    """收集元素直接子节点里的几何。``MultiGeometry`` 和边界环再往下走一层。"""
    parts: list[MapPart] = []
    for child in element:
        parts.extend(_parts_from_geometry(child))
    return parts


def _parts_from_geometry(element: Element) -> list[MapPart]:
    """把一种 KML 几何转成一段或多段 ``MapPart``。不认识的标签忽略。"""
    tag = _local(element.tag)
    if tag == "Point":
        vertices = _coordinates_of(element)
        if not vertices:
            return []
        return [MapPart(GeometryKind.POINT, (vertices[0],))]
    if tag == "LineString":
        part = _line_part(_coordinates_of(element), prefer_ring=False)
        return [] if part is None else [part]
    if tag == "LinearRing":
        part = _line_part(_coordinates_of(element), prefer_ring=True)
        return [] if part is None else [part]
    if tag == "Polygon":
        parts: list[MapPart] = []
        for child in element:
            if _local(child.tag) in _BOUNDARY_TAGS:
                parts.extend(_collect_parts(child))
        return parts
    if tag == "MultiGeometry":
        return _collect_parts(element)
    if tag in _GEOMETRY_TAGS:
        return _collect_parts(element)
    return []


def _line_part(vertices: list[tuple[float, float]], *, prefer_ring: bool) -> MapPart | None:
    """折线至少两个点；闭合环在未闭合时补上起点。"""
    if len(vertices) < 2:
        return None
    closed = len(vertices) >= 4 and vertices[0] == vertices[-1]
    if prefer_ring and len(vertices) >= 3 and not closed:
        vertices = [*vertices, vertices[0]]
        closed = True
    kind = GeometryKind.RING if closed else GeometryKind.LINE
    return MapPart(kind, tuple(vertices))


def _coordinates_of(element: Element) -> list[tuple[float, float]]:
    """读取直接子节点 ``coordinates``。经度、纬度超出范围的记号丢掉。"""
    for child in element:
        if _local(child.tag) == "coordinates" and child.text:
            return _parse_coordinates(child.text)
    return []


def _parse_coordinates(text: str) -> list[tuple[float, float]]:
    """解析 ``经度,纬度,高程`` 序列。高程不参与预览。"""
    points: list[tuple[float, float]] = []
    for token in text.split():
        bits = token.split(",")
        if len(bits) < 2:
            continue
        try:
            lon = float(bits[0])
            lat = float(bits[1])
        except ValueError:
            continue
        if not (-180.0 <= lon <= 180.0 and -90.0 <= lat <= 90.0):
            continue
        points.append((lon, lat))
    return points


def _direct_text(element: Element, local_name: str) -> str:
    """只读直接子元素的文本，避免把嵌套地标的名字算到父级上。"""
    for child in element:
        if _local(child.tag) == local_name and child.text:
            return child.text.strip()
    return ""


def _local(tag: str) -> str:
    """去掉 XML 命名空间，只留标签本地名。"""
    return tag.rsplit("}", 1)[-1]


