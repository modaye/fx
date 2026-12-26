"""把奥维经纬度纠偏到 WGS84，再投到和卫星瓦片相同的 Web 墨卡托。

纠偏和投影都不自己写公式：

* CGCS2000（EPSG:4490）→ WGS84（EPSG:4326）用 ``pyproj``。两者在地面上通常差不到 1 米。
* GCJ-02、BD-09 → WGS84 用 ``xyconvert``。火星坐标在四川一带会偏几百米，不纠偏就会离开山谷。
* WGS84 → Web 墨卡托（EPSG:3857）仍用 ``pyproj``。瓦片编号和瓦片范围用 ``mercantile``，
  它和 EPSG:3857 是同一套球面墨卡托。

``MapCamera`` 只负责屏幕上的平移、缩放和旋转，不再涉及椭球。
"""

from __future__ import annotations

import math
from array import array
from collections.abc import Iterable

import mercantile
import numpy as np
import xyconvert
from pyproj import Transformer

from fx.features.map.domain.document import GeometryKind, MapDocument, SourceCrs

__all__ = [
    "TILE_PIXELS",
    "MapCamera",
    "WebMercatorProjector",
    "corridor_rotation",
    "covering_tiles",
    "lonlat_bounds_to_wgs84",
    "describe_crs",
    "gcj02_mercator_to_wgs84_mercator",
    "mercator_to_lonlat",
    "parse_source_crs",
    "tile_mercator_bounds",
    "zoom_for_scale",
]

TILE_PIXELS = 256
_TILE_LIMIT = 48

DEGENERATE_SPAN_METERS = 1_000.0
"""退化包围盒（单点地物）按这么多米显示，避免缩放倍数失控。"""


class WebMercatorProjector:
    """把一批经纬度变成墨卡托米。转换器按进程缓存，避免每个地物都重建。"""

    _to_mercator: Transformer | None = None
    _from_mercator: Transformer | None = None
    _from_cgcs2000: Transformer | None = None

    def __init__(self, source: SourceCrs) -> None:
        self.source = source if source is not SourceCrs.UNKNOWN else SourceCrs.WGS84

    def project_vertices(self, vertices: Iterable[tuple[float, float]]) -> tuple[np.ndarray, np.ndarray]:
        """``(经度, 纬度)`` 序列 → 墨卡托 ``x``、``y``（米）。空序列返回两个空数组。"""
        points = list(vertices)
        if not points:
            empty = np.empty(0, dtype=np.float64)
            return empty, empty
        raw = np.asarray(points, dtype=np.float64)
        return self._project(raw[:, 0], raw[:, 1])

    def project_one(self, lon: float, lat: float) -> tuple[float, float]:
        """单点投影，给走廊方向和点选用。"""
        xs, ys = self.project_vertices(((lon, lat),))
        return float(xs[0]), float(ys[0])

    def project_flat(self, vertices: Iterable[tuple[float, float]]) -> array:
        """投影后收成 ``x0, y0, x1, y1 …``，画布抽稀直接用这个数组。"""
        xs, ys = self.project_vertices(vertices)
        paired = np.empty(xs.size * 2, dtype=np.float64)
        paired[0::2] = xs
        paired[1::2] = ys
        coords = array("d")
        coords.frombytes(paired.tobytes())
        return coords

    def _project(self, lon: np.ndarray, lat: np.ndarray) -> tuple[np.ndarray, np.ndarray]:
        wgs_lon, wgs_lat = self._to_wgs84(lon, lat)
        xs, ys = self._mercator().transform(wgs_lon, wgs_lat)
        return np.asarray(xs, dtype=np.float64), np.asarray(ys, dtype=np.float64)

    def _to_wgs84(self, lon: np.ndarray, lat: np.ndarray) -> tuple[np.ndarray, np.ndarray]:
        if self.source is SourceCrs.GCJ02:
            converted = xyconvert.gcj2wgs(np.column_stack((lon, lat)))
            return converted[:, 0], converted[:, 1]
        if self.source is SourceCrs.BD09:
            converted = xyconvert.bd2wgs(np.column_stack((lon, lat)))
            return converted[:, 0], converted[:, 1]
        if self.source is SourceCrs.CGCS2000:
            xs, ys = self._cgcs2000().transform(lon, lat)
            return np.asarray(xs, dtype=np.float64), np.asarray(ys, dtype=np.float64)
        return lon, lat

    @classmethod
    def _mercator(cls) -> Transformer:
        if cls._to_mercator is None:
            cls._to_mercator = Transformer.from_crs("EPSG:4326", "EPSG:3857", always_xy=True)
        return cls._to_mercator

    @classmethod
    def _inverse_mercator(cls) -> Transformer:
        if cls._from_mercator is None:
            cls._from_mercator = Transformer.from_crs("EPSG:3857", "EPSG:4326", always_xy=True)
        return cls._from_mercator

    @classmethod
    def _cgcs2000(cls) -> Transformer:
        if cls._from_cgcs2000 is None:
            cls._from_cgcs2000 = Transformer.from_crs("EPSG:4490", "EPSG:4326", always_xy=True)
        return cls._from_cgcs2000


def parse_source_crs(labels: Iterable[str]) -> SourceCrs:
    """从 ``OvCoordType`` 文本认出坐标系。几种写法同时出现时，优先采用会真正产生偏移的那种。"""
    found: set[SourceCrs] = set()
    for label in labels:
        found.add(_one_label(label))
    found.discard(SourceCrs.UNKNOWN)
    for preferred in (SourceCrs.GCJ02, SourceCrs.BD09, SourceCrs.CGCS2000, SourceCrs.WGS84):
        if preferred in found:
            return preferred
    return SourceCrs.UNKNOWN


def describe_crs(crs: SourceCrs, labels: Iterable[str]) -> str:
    """状态栏用的一句话：文件写了什么，预览按什么对齐瓦片。"""
    shown = "、".join(sorted({label.strip() for label in labels if label.strip()})) or "未标注"
    if crs is SourceCrs.GCJ02:
        action = "已从 GCJ-02 纠偏到 WGS84，再按 Web 墨卡托与卫星瓦片对齐。"
    elif crs is SourceCrs.BD09:
        action = "已从 BD-09 纠偏到 WGS84，再按 Web 墨卡托与卫星瓦片对齐。"
    elif crs is SourceCrs.CGCS2000:
        action = "已用 pyproj 从 CGCS2000 转到 WGS84（两者几乎重合），再按 Web 墨卡托与卫星瓦片对齐。"
    elif crs is SourceCrs.WGS84:
        action = "按 WGS84 投到 Web 墨卡托，与卫星瓦片对齐。"
    else:
        action = "未标注坐标系，按 WGS84 投到 Web 墨卡托。若和影像错位，可改成 GCJ-02。"
    return f"坐标系 {shown}。{action}"


def corridor_rotation(document: MapDocument, projector: WebMercatorProjector) -> float | None:
    """
    最长折线从起点指向终点时，把它放平（起点在左、终点在右）所需的旋转角。

    没有折线时返回 ``None``。
    """
    longest: tuple[tuple[float, float], ...] | None = None
    longest_count = 1
    for feature in document.features:
        for part in feature.parts:
            if part.kind is not GeometryKind.LINE:
                continue
            count = len(part.vertices)
            if count > longest_count:
                longest = part.vertices
                longest_count = count
    if longest is None:
        return None
    x0, y0 = projector.project_one(longest[0][0], longest[0][1])
    x1, y1 = projector.project_one(longest[-1][0], longest[-1][1])
    return MapCamera.align_rotation(x1 - x0, y1 - y0)


def zoom_for_scale(scale: float) -> int:
    """
    选择让一张瓦片大约占 256 屏幕像素的级别。

    世界宽度取自 ``mercantile`` 的 0 级瓦片，不另写地球半径。
    """
    if scale <= 0:
        return 1
    world = mercantile.xy_bounds(0, 0, 0)
    zoom = math.log2(scale * (world.right - world.left) / TILE_PIXELS)
    return max(0, min(19, int(round(zoom))))


def tile_mercator_bounds(tx: int, ty: int, zoom: int) -> tuple[float, float, float, float]:
    """瓦片的 Web 墨卡托范围 ``(west, south, east, north)``，单位米。"""
    box = mercantile.xy_bounds(tx, ty, zoom)
    return box.left, box.bottom, box.right, box.top


def mercator_to_lonlat(xs, ys) -> tuple[np.ndarray, np.ndarray]:  # noqa: ANN001
    """
    Web 墨卡托米 → ``(经度, 纬度)``。

    与 :meth:`WebMercatorProjector._inverse_mercator` 共用同一个 transformer，
    不另写反算公式。

    参数:
        xs: 墨卡托 x 坐标，标量或数组。
        ys: 墨卡托 y 坐标，同上。

    返回:
        两个一维 ``float64`` 数组。传入标量时长度为 1，调用方不必区分标量与序列。
    """
    transformer = WebMercatorProjector._inverse_mercator()
    lons, lats = transformer.transform(xs, ys)
    return (
        np.atleast_1d(np.asarray(lons, dtype=np.float64)),
        np.atleast_1d(np.asarray(lats, dtype=np.float64)),
    )


def gcj02_mercator_to_wgs84_mercator(xs, ys) -> tuple[np.ndarray, np.ndarray]:  # noqa: ANN001
    """
    把「GCJ-02 网格下的 Web 墨卡托米」纠正到「WGS84 墨卡托米」。

    高德、腾讯瓦片的编号是在火星坐标（GCJ-02）网格上算的，
    而线路按 WGS84 投影。两者在四川一带差三四百米，z16 上有两百多像素，
    不纠偏线路会跑到河对岸。天地图 ``_w`` 瓦片走球面墨卡托，不走这一步。

    做法是三步，每一步都用现成的库，不自己写偏移公式：

    1. 墨卡托米 → 经纬度（此时数值其实是 GCJ-02 经纬度）；
    2. 用 ``xyconvert.gcj2wgs`` 纠偏到 WGS84；
    3. 再用 ``pyproj`` 投回墨卡托米。

    参数:
        xs: GCJ-02 网格下的墨卡托 x，标量或数组。
        ys: 同上，墨卡托 y。

    返回:
        纠正后的 WGS84 墨卡托 ``(x, y)``，两个 ``float64`` 数组。
    """
    lon, lat = mercator_to_lonlat(xs, ys)
    converted = xyconvert.gcj2wgs(np.column_stack((lon.ravel(), lat.ravel())))
    wgs_lon = np.asarray(converted[:, 0], dtype=np.float64).reshape(lon.shape)
    wgs_lat = np.asarray(converted[:, 1], dtype=np.float64).reshape(lat.shape)
    transformer = WebMercatorProjector._mercator()
    out_x, out_y = transformer.transform(wgs_lon, wgs_lat)
    return np.asarray(out_x, dtype=np.float64), np.asarray(out_y, dtype=np.float64)


def lonlat_bounds_to_wgs84(
    bounds: tuple[float, float, float, float],
    source: SourceCrs,
) -> tuple[float, float, float, float]:
    """把文档坐标系下的经纬度包围盒四角纠偏到 WGS84，供 Overpass 查询。"""
    west, south, east, north = bounds
    projector = WebMercatorProjector(source)
    corners = ((west, south), (west, north), (east, south), (east, north))
    wgs: list[tuple[float, float]] = []
    for lon, lat in corners:
        converted_lon, converted_lat = projector._to_wgs84(
            np.asarray([lon], dtype=np.float64),
            np.asarray([lat], dtype=np.float64),
        )
        wgs.append((float(converted_lon[0]), float(converted_lat[0])))
    lons = [item[0] for item in wgs]
    lats = [item[1] for item in wgs]
    return min(lons), min(lats), max(lons), max(lats)


def _tile_lonlat_range(
    bounds: tuple[float, float, float, float],
    *,
    gcj_grid: bool,
) -> tuple[float, float, float, float] | None:
    """WGS84 墨卡托范围 → 瓦片编号所用的经纬度范围。GCJ 网格要先转回火星坐标。"""
    west, south, east, north = bounds
    if east < west or north < south:
        return None
    transformer = WebMercatorProjector._inverse_mercator()
    lons, lats = transformer.transform((west, east, west, east), (south, south, north, north))
    lon_values = [float(value) for value in np.atleast_1d(lons)]
    lat_values = [float(value) for value in np.atleast_1d(lats)]
    if gcj_grid:
        converted = xyconvert.wgs2gcj(np.column_stack((lon_values, lat_values)))
        lon_values = [float(value) for value in converted[:, 0]]
        lat_values = [float(value) for value in converted[:, 1]]
    return min(lon_values), min(lat_values), max(lon_values), max(lat_values)


def covering_tiles(
    bounds: tuple[float, float, float, float],
    zoom: int,
    *,
    limit: int = _TILE_LIMIT,
    gcj_grid: bool = False,
) -> list[tuple[int, int, int]]:
    """覆盖一块墨卡托范围的瓦片 ``(z, x, y)``。太多时只留视口中心附近。"""
    ranged = _tile_lonlat_range(bounds, gcj_grid=gcj_grid)
    if ranged is None:
        return []
    lon0, lat0, lon1, lat1 = ranged
    upper = mercantile.tile(lon0, lat1, zoom)
    lower = mercantile.tile(lon1, lat0, zoom)
    max_index = (1 << zoom) - 1
    x0 = min(max(min(upper.x, lower.x), 0), max_index)
    x1 = min(max(max(upper.x, lower.x), 0), max_index)
    y0 = min(max(min(upper.y, lower.y), 0), max_index)
    y1 = min(max(max(upper.y, lower.y), 0), max_index)
    count = (x1 - x0 + 1) * (y1 - y0 + 1)
    if count > limit:
        side = max(int(math.sqrt(limit)), 1)
        half = side // 2
        cx = (x0 + x1) // 2
        cy = (y0 + y1) // 2
        x0 = min(max(cx - half, 0), max_index)
        y0 = min(max(cy - half, 0), max_index)
        x1 = min(x0 + side - 1, max_index)
        y1 = min(y0 + side - 1, max_index)
    return [(zoom, tx, ty) for tx in range(x0, x1 + 1) for ty in range(y0, y1 + 1)]


class MapCamera:
    """把墨卡托平面映到屏幕。``rotation`` 为绕视口中心的逆时针角，y 轴朝北。"""

    __slots__ = ("center_x", "center_y", "scale", "rotation", "_sin", "_cos")

    def __init__(self) -> None:
        self.center_x = 0.0
        self.center_y = 0.0
        self.scale = 1.0
        self.rotation = 0.0
        self._sin = 0.0
        self._cos = 1.0

    def set_rotation(self, radians: float) -> None:
        """设置旋转角，并缓存正弦余弦。不要直接改 ``rotation``。"""
        self.rotation = radians
        self._sin = math.sin(radians)
        self._cos = math.cos(radians)

    @staticmethod
    def align_rotation(dx: float, dy: float) -> float:
        """让向量 ``(dx, dy)`` 指向屏幕右方所需的逆时针角。短于 1 米时保持北朝上。"""
        if dx * dx + dy * dy < 1.0:
            return 0.0
        return -math.atan2(dy, dx)

    def world_to_screen(self, x: float, y: float, width: float, height: float) -> tuple[float, float]:
        """墨卡托米 → 屏幕像素。屏幕 y 向下。"""
        dx = x - self.center_x
        dy = y - self.center_y
        rx = self._cos * dx - self._sin * dy
        ry = self._sin * dx + self._cos * dy
        return width / 2 + rx * self.scale, height / 2 - ry * self.scale

    def screen_to_world(self, sx: float, sy: float, width: float, height: float) -> tuple[float, float]:
        """屏幕像素 → 墨卡托米。``scale`` 必须大于 0。"""
        rx = (sx - width / 2) / self.scale
        ry = -(sy - height / 2) / self.scale
        dx = self._cos * rx + self._sin * ry
        dy = -self._sin * rx + self._cos * ry
        return self.center_x + dx, self.center_y + dy

    def pan_pixels(self, dsx: float, dsy: float) -> None:
        """按屏幕像素平移。内容跟着光标走。"""
        if self.scale <= 0:
            return
        rx = dsx / self.scale
        ry = -dsy / self.scale
        self.center_x -= self._cos * rx + self._sin * ry
        self.center_y -= -self._sin * rx + self._cos * ry

    def recenter_on(self, world_x: float, world_y: float, sx: float, sy: float, width: float, height: float) -> None:
        """改过 ``scale`` 之后，让这个世界点仍落在原来的屏幕位置。"""
        rx = (sx - width / 2) / self.scale
        ry = -(sy - height / 2) / self.scale
        self.center_x = world_x - (self._cos * rx + self._sin * ry)
        self.center_y = world_y - (-self._sin * rx + self._cos * ry)

    def visible_bounds(self, width: float, height: float) -> tuple[float, float, float, float]:
        """视口四角在墨卡托平面上的外接矩形。"""
        corners = (
            self.screen_to_world(0, 0, width, height),
            self.screen_to_world(width, 0, width, height),
            self.screen_to_world(width, height, width, height),
            self.screen_to_world(0, height, width, height),
        )
        xs = [point[0] for point in corners]
        ys = [point[1] for point in corners]
        return min(xs), min(ys), max(xs), max(ys)

    def fit(self, bounds: tuple[float, float, float, float], width: float, height: float, pad: float) -> None:
        """
        把一块墨卡托范围放进视口。旋转后的外接框也要落在留白之内。

        单点地物（塔位）的宽高都是 0。此时不能直接按 1e-6 除，否则缩放会飞到
        一亿倍以上，屏幕坐标溢出到 ``int`` 之外，绘制阶段抛 ``OverflowError``。
        退化成单点时按一个固定窗口显示，效果是「以该点为中心放大到街区级」。
        """
        min_x, min_y, max_x, max_y = bounds
        span_x, span_y = _usable_span(min_x, max_x), _usable_span(min_y, max_y)
        cos_r = abs(self._cos)
        sin_r = abs(self._sin)
        rotated_w = cos_r * span_x + sin_r * span_y
        rotated_h = sin_r * span_x + cos_r * span_y
        self.scale = min(max(width - pad * 2, 1.0) / rotated_w, max(height - pad * 2, 1.0) / rotated_h)
        self.center_x = (min_x + max_x) / 2
        self.center_y = (min_y + max_y) / 2


def _usable_span(low: float, high: float) -> float:
    """
    单轴跨度，退化成一个点时给一个可用的最小跨度。

    ``DEGENERATE_SPAN_METERS`` 是墨卡托平面上的米数。1 公里左右在屏幕上对应
    「能看清周边地形、又不至于把缩放推到极点」的范围，与奥维里双击塔位的观感接近。
    """
    span = high - low
    if span >= DEGENERATE_SPAN_METERS:
        return span
    return DEGENERATE_SPAN_METERS


def _one_label(label: str) -> SourceCrs:
    compact = label.upper().replace("-", "").replace("_", "").replace(" ", "")
    if "GCJ" in compact or "火星" in label or "高德" in label:
        return SourceCrs.GCJ02
    if "BD09" in compact or "BAIDU" in compact or "百度" in label:
        return SourceCrs.BD09
    if "CGCS" in compact or compact in {"4490", "EPSG4490"}:
        return SourceCrs.CGCS2000
    if "WGS" in compact or "4326" in compact:
        return SourceCrs.WGS84
    return SourceCrs.UNKNOWN
