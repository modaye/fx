"""用 good9527/pyovobj 读压缩版 ``.ovobj``，并转成 :class:`MapDocument`。

现场常见的未压缩 ``OviO`` 样本（demo2、阿坝施工标）解压会失败，
那种文件仍走 :mod:`fx.features.map.infrastructure.ovital.ovobj` 的自研扫描。
本模块只负责：

1. 调用 ``pyovobj.read_ovobj``（zlib 容器格式）
2. 把 GeoDataFrame 收成统一的 :class:`MapDocument`
"""

from __future__ import annotations

import tempfile
from pathlib import Path
from typing import Any

from loguru import logger

from fx.features.map.infrastructure.ovital.errors import OvitalDecodeError
from fx.features.map.infrastructure.ovital.model import (
    GeometryKind,
    MapDocument,
    MapFeature,
    MapPart,
    SourceCrs,
)
from fx.features.map.infrastructure.ovital.projection import describe_crs

__all__ = [
    "geodataframe_to_map_document",
    "read_ovobj_via_pyovobj",
    "try_decompress_ovobj",
]


def try_decompress_ovobj(data: bytes) -> bytes | None:
    """
    尝试按 pyovobj 的多策略解压。

    未压缩样本会失败并返回 ``None``，调用方应继续扫原始字节。

    先用 ``_looks_compressed`` 判断有没有 zlib 头。现场样本大多是未压缩的
    ``OviO``，直接 import pyovobj 再抛异常要几十毫秒；用 ``bytes.find``
    在 C 层扫两个字节就能排除掉。
    """
    if not _looks_compressed(data):
        return None
    try:
        from pyovobj.core.decompressor import decompress_ovobj
    except ImportError:
        return None
    try:
        payload = decompress_ovobj(data)
    except Exception as exc:  # noqa: BLE001
        logger.debug("pyovobj 解压失败，改用原始字节扫描: {}", exc)
        return None
    if not payload or payload == data:
        return None
    return payload


def _looks_compressed(data: bytes) -> bool:
    """
    字节里是否有 zlib 压缩流的痕迹。

    与 ``pyovobj`` 自己的判定保持一致：它在整个文件里滑动查找
    ``78 01/5E/9C/DA`` 四种 zlib 头。这里用 ``bytes.find`` 在 C 层扫，
    比 Python 逐字节快几个数量级，也不会漏掉靠后的载荷。
    找不到就说明是未压缩样本，没必要去试 pyovobj。
    """
    if len(data) < 6:
        return False
    for second in _ZLIB_SECOND_BYTES:
        magic = bytes((0x78, second))
        if data.find(magic, 4) >= 0:
            return True
    return False


_ZLIB_SECOND_BYTES = (0x01, 0x5E, 0x9C, 0xDA)


def read_ovobj_via_pyovobj(data: bytes, *, name: str = "") -> MapDocument | None:
    """
    把字节写成临时文件后交给 ``pyovobj.read_ovobj``。

    解压或解析失败时返回 ``None``，由调用方回退自研扫描。
    """
    try:
        from pyovobj import read_ovobj
    except ImportError:
        logger.debug("未安装 pyovobj，跳过压缩格式解析")
        return None
    suffix = Path(name).suffix.lower() or ".ovobj"
    try:
        with tempfile.NamedTemporaryFile(suffix=suffix, delete=False) as handle:
            handle.write(data)
            temp_path = Path(handle.name)
    except OSError as exc:
        logger.warning("无法为 pyovobj 写临时文件: {}", exc)
        return None
    try:
        frame = read_ovobj(str(temp_path), auto_heal=False, compute_metrics=False)
    except Exception as exc:  # noqa: BLE001
        logger.debug("pyovobj 读取失败: {}", exc)
        return None
    finally:
        try:
            temp_path.unlink(missing_ok=True)
        except OSError:
            pass
    if frame is None or len(frame) == 0:
        return None
    try:
        return geodataframe_to_map_document(frame, name=name)
    except OvitalDecodeError:
        return None


def geodataframe_to_map_document(frame: Any, *, name: str = "") -> MapDocument:
    """
    GeoDataFrame → :class:`MapDocument`。

    坐标按 GeoPandas 惯例视为 ``(经度, 纬度)``。支持点、线、面及其 Multi 形态。
    """
    features: list[MapFeature] = []
    for index, row in frame.iterrows():
        geometry = row.geometry if hasattr(row, "geometry") else None
        if geometry is None or getattr(geometry, "is_empty", False):
            continue
        parts = _geometry_parts(geometry)
        if not parts:
            continue
        label = _row_name(row, index)
        features.append(
            MapFeature(
                id=f"pyovobj-{index}",
                name=label,
                folder=_row_folder(row),
                parts=tuple(parts),
            )
        )
    if not features:
        raise OvitalDecodeError("pyovobj 未解出可显示的几何。")
    title = Path(name).stem or "未命名地图"
    return MapDocument(
        name=title,
        source_format="ovobj",
        coordinate_note=describe_crs(SourceCrs.WGS84, ()),
        features=tuple(features),
        source_crs=SourceCrs.WGS84,
    )


def _row_name(row: Any, index: object) -> str:
    """从常见列名里取地物名称。"""
    for key in ("NAME", "name", "Name", "标牌", "TITLE", "title", "label", "LABEL"):
        if key not in getattr(row, "index", []):
            continue
        value = row[key]
        if value is None:
            continue
        text = str(value).strip()
        if text and text.lower() != "nan":
            return text
    return f"要素{index}"


def _row_folder(row: Any) -> str:
    """文件夹/分组属性，没有就空串。"""
    for key in ("FOLDER", "folder", "Folder", "分组", "GROUP", "group"):
        if key not in getattr(row, "index", []):
            continue
        value = row[key]
        if value is None:
            continue
        text = str(value).strip()
        if text and text.lower() != "nan":
            return text
    return ""


def _geometry_parts(geometry: Any) -> list[MapPart]:
    """把 Shapely 几何拆成预览用的点/线/环。"""
    kind = geometry.geom_type
    if kind == "Point":
        return [MapPart(GeometryKind.POINT, ((float(geometry.x), float(geometry.y)),))]
    if kind == "MultiPoint":
        return [
            MapPart(GeometryKind.POINT, ((float(point.x), float(point.y)),))
            for point in geometry.geoms
        ]
    if kind == "LineString":
        vertices = _line_vertices(geometry)
        return [MapPart(GeometryKind.LINE, vertices)] if len(vertices) >= 2 else []
    if kind == "MultiLineString":
        parts: list[MapPart] = []
        for line in geometry.geoms:
            vertices = _line_vertices(line)
            if len(vertices) >= 2:
                parts.append(MapPart(GeometryKind.LINE, vertices))
        return parts
    if kind == "Polygon":
        return _polygon_parts(geometry)
    if kind == "MultiPolygon":
        parts = []
        for polygon in geometry.geoms:
            parts.extend(_polygon_parts(polygon))
        return parts
    if kind == "GeometryCollection":
        parts = []
        for child in geometry.geoms:
            parts.extend(_geometry_parts(child))
        return parts
    return []


def _line_vertices(line: Any) -> tuple[tuple[float, float], ...]:
    """LineString 顶点 → ``(经度, 纬度)``。"""
    return tuple((float(x), float(y)) for x, y, *_rest in line.coords)


def _polygon_parts(polygon: Any) -> list[MapPart]:
    """外环必收；内环（洞）有足够顶点时一并保留。"""
    parts: list[MapPart] = []
    exterior = _ring_vertices(polygon.exterior)
    if len(exterior) >= 3:
        parts.append(MapPart(GeometryKind.RING, exterior))
    for interior in polygon.interiors:
        hole = _ring_vertices(interior)
        if len(hole) >= 3:
            parts.append(MapPart(GeometryKind.RING, hole))
    return parts


def _ring_vertices(ring: Any) -> tuple[tuple[float, float], ...]:
    """闭合环顶点。"""
    return tuple((float(x), float(y)) for x, y, *_rest in ring.coords)
