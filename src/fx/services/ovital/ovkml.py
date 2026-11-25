"""读取奥维导出的 KML（``.ovkml`` / ``.kml``）。

奥维的 ``.ovkml`` 是带 ``OvCoordType`` 的 KML 2.2。坐标已是经纬度（度），
常见标注为 CGCS2000。预览按地理坐标直接画，不做投影换算。
"""

from __future__ import annotations

import xml.etree.ElementTree as ET
from pathlib import Path
from xml.etree.ElementTree import Element

from fx.services.ovital.errors import OvitalDecodeError, OvitalFormatError
from fx.services.ovital.model import GeometryKind, MapDocument, MapFeature, MapPart

__all__ = ["read_ovkml_bytes"]

_GEOMETRY_TAGS = frozenset({"Point", "LineString", "LinearRing", "Polygon", "MultiGeometry"})
_BOUNDARY_TAGS = frozenset({"outerBoundaryIs", "innerBoundaryIs"})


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
    _walk(root, [], features, coord_types)
    if not features:
        raise OvitalDecodeError("文件里没有可显示的点或线。")
    return MapDocument(
        name=title,
        source_format="ovkml",
        coordinate_note=_coordinate_note(coord_types),
        features=tuple(features),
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
) -> None:
    """按文件夹层级收集地物。只向下进入文件夹和文档，不把样式当成几何。"""
    for child in element:
        tag = _local(child.tag)
        if tag == "Folder":
            title = _direct_text(child, "name") or "未命名文件夹"
            folders.append(title)
            _walk(child, folders, features, coord_types)
            folders.pop()
        elif tag in {"Document", "kml"}:
            _walk(child, folders, features, coord_types)
        elif tag == "Placemark":
            feature = _read_placemark(child, folders, len(features))
            if feature is None:
                continue
            features.append(feature)
            note = _direct_text(child, "OvCoordType")
            if note:
                coord_types.add(note)


def _read_placemark(element: Element, folders: list[str], index: int) -> MapFeature | None:
    """读一个地标。没有有效顶点时返回 ``None``，让空样式块不进预览。"""
    parts = _collect_parts(element)
    if not parts:
        return None
    label = _direct_text(element, "name") or "未命名"
    return MapFeature(
        id=f"ovkml-{index:04d}",
        name=label,
        folder=" / ".join(folders),
        parts=tuple(parts),
    )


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


def _coordinate_note(coord_types: set[str]) -> str:
    """把文件里的 ``OvCoordType`` 收成一句说明。"""
    if not coord_types:
        label = "未标注"
    elif len(coord_types) == 1:
        label = next(iter(coord_types))
    else:
        label = "、".join(sorted(coord_types))
    return f"经纬度（度），坐标系 {label}。按地理坐标直接显示，未做投影换算。"
