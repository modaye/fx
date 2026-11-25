"""奥维地图预览用的统一几何模型。

``.ovkml`` 与 ``.ovobj`` 读完都落到这里。画布只依赖本模型，
不关心源文件的字节布局。坐标一律是 ``(经度, 纬度)``，单位为度。
"""

from __future__ import annotations

from dataclasses import dataclass
from enum import Enum

__all__ = [
    "FeatureStyle",
    "GeometryKind",
    "MapDocument",
    "MapFeature",
    "MapPart",
    "SourceCrs",
]


class GeometryKind(Enum):
    """一段可绘制几何的种类。"""

    POINT = "point"
    LINE = "line"
    RING = "ring"


@dataclass(frozen=True, slots=True)
class FeatureStyle:
    """
    地物自带的显示样式，来自文件里的 ``Style/LineStyle``。

    KML 的颜色是 ``aabbggrr``（Alpha、蓝、绿、红），这里转成 ``#rrggbb`` 并单独保留透明度，
    避免把 KML 的字节序漏到画布层。``None`` 表示文件没有声明，画布按文件夹配色。
    """

    color: str | None = None
    """``#rrggbb`` 形式的线条颜色。"""

    opacity: float = 1.0
    """0~1 的不透明度。KML 的 Alpha 通道，255 为完全不透明。"""

    width: float | None = None
    """KML ``LineStyle/width`` 的原始值，单位是像素。"""

    @property
    def is_empty(self) -> bool:
        """没有任何可用信息时，画布应回退到文件夹配色。"""
        return self.color is None


class SourceCrs(Enum):
    """文件声明的地理坐标系。真正的换算在投影模块里，用 pyproj / xyconvert 完成。"""

    UNKNOWN = "unknown"
    WGS84 = "wgs84"
    CGCS2000 = "cgcs2000"
    GCJ02 = "gcj02"
    BD09 = "bd09"


@dataclass(frozen=True, slots=True)
class MapPart:
    """一条点、折线或闭合环。顶点为 ``(经度, 纬度)``。"""

    kind: GeometryKind
    vertices: tuple[tuple[float, float], ...]


@dataclass(frozen=True, slots=True)
class MapFeature:
    """一个地物：名称、所在文件夹、以及一段或多段几何。"""

    id: str
    name: str
    folder: str
    parts: tuple[MapPart, ...]

    style: FeatureStyle | None = None
    """文件里声明的样式。``None`` 表示沿用文件夹配色。"""

    description: str = ""
    """``<description>`` 里的备注，读不到时为空串。"""

    @property
    def point_count(self) -> int:
        """全部顶点数量，用于状态栏和对象列表提示。"""
        return sum(len(part.vertices) for part in self.parts)

    def bounds(self) -> tuple[float, float, float, float] | None:
        """``(最小经度, 最小纬度, 最大经度, 最大纬度)``。没有顶点时返回 ``None``。"""
        return _bounds(vertex for part in self.parts for vertex in part.vertices)


@dataclass(frozen=True, slots=True)
class MapDocument:
    """一份可预览的奥维地图。"""

    name: str
    source_format: str
    """``ovkml`` 或 ``ovobj``。"""

    coordinate_note: str
    """给状态栏用的坐标系说明。模型里仍是经纬度，画布显示时再投到 Web 墨卡托。"""

    features: tuple[MapFeature, ...]

    source_crs: SourceCrs = SourceCrs.UNKNOWN
    """``OvCoordType`` 认出的坐标系。没标注时为 ``UNKNOWN``，预览按 WGS84 处理。"""

    @property
    def point_count(self) -> int:
        """全部地物的顶点总数。"""
        return sum(feature.point_count for feature in self.features)

    def bounds(self) -> tuple[float, float, float, float] | None:
        """整图范围。没有顶点时返回 ``None``。"""
        return _bounds(vertex for feature in self.features for part in feature.parts for vertex in part.vertices)


def _bounds(vertices) -> tuple[float, float, float, float] | None:  # noqa: ANN001
    """合并一组 ``(经度, 纬度)`` 的外接矩形。"""
    min_lon = min_lat = max_lon = max_lat = None
    for lon, lat in vertices:
        if min_lon is None:
            min_lon = max_lon = lon
            min_lat = max_lat = lat
            continue
        min_lon = min(min_lon, lon)
        max_lon = max(max_lon, lon)
        min_lat = min(min_lat, lat)
        max_lat = max(max_lat, lat)
    if min_lon is None or min_lat is None or max_lon is None or max_lat is None:
        return None
    return min_lon, min_lat, max_lon, max_lat
