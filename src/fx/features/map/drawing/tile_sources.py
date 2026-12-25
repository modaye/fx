"""底图瓦片源的声明式描述。

一个 :class:`TileSource` 说清五件事：URL 模板、坐标系网格、可用级别、来源署名、
以及绘制不透明度。画布和瓦片下载层只认这个对象，不再各自硬编码 URL。

## 为什么坐标系要写在数据源里

XYZ 瓦片的编号是在某个具体网格上算出来的，而线路按 WGS84 投影。两套坐标系的差别
不是"精度问题"，是坐标系定义不同：

* ``WGS84``：Esri、OSM、OpenTopoMap 的网格。和线路直接对齐，变换是轴对齐矩形。
* ``GCJ02``：高德、腾讯的网格。同一像素对应的大地坐标偏 300~400 米。
  在广元实测：高德影像相对 Esri 影像偏东 347 米、偏北 274 米，
  与 ``xyconvert`` 算出的理论偏移（东 346 米、北 270 米）吻合。

因此瓦片要贴到线路底下，必须先问数据源"你在哪套网格上"，再决定是否纠偏。
纠偏精度实测小于半个像素，见 :func:`~fx.features.map.infrastructure.ovital.projection.gcj02_mercator_to_wgs84_mercator`。
"""

from __future__ import annotations

from dataclasses import dataclass
from enum import Enum

__all__ = [
    "AMAP_LABELS",
    "AMAP_SATELLITE",
    "ESRI_TRANSPORTATION",
    "ESRI_WORLD_IMAGERY",
    "OPENSTREETMAP",
    "OPENTOPOMAP",
    "TileGrid",
    "TileSource",
    "builtin_tile_sources",
    "default_tile_source",
]


class TileGrid(Enum):
    """瓦片编号所在的坐标网格。"""

    WGS84 = "wgs84"
    """国际标准的球面墨卡托网格。Esri、OSM、OpenTopoMap 都用这个。"""

    GCJ02 = "gcj02"
    """国测局火星坐标网格。高德、腾讯、天地图用这个，贴图前必须纠偏。"""

    @property
    def needs_correction(self) -> bool:
        """该网格的瓦片是否需要纠偏才能贴到 WGS84 的线路上。"""
        return self is TileGrid.GCJ02


@dataclass(frozen=True, slots=True)
class TileSource:
    """一个 XYZ 瓦片数据源的完整描述。不可变，可安全地当作字典键或跨线程传。"""

    key: str
    """稳定的内部标识，用于缓存目录名和用户偏好持久化。不要翻译。"""

    label: str
    """下拉框里显示的中文名。"""

    url_template: str
    """带 ``{z}`` / ``{x}`` / ``{y}`` 占位符的地址。"""

    attribution: str
    """画在画布角落的来源说明。授权要求署名时必须写全。"""

    grid: TileGrid = TileGrid.WGS84
    """瓦片编号所在网格。国内源要显式写成 ``GCJ02``。"""

    min_zoom: int = 0
    """最小可用级别。低于此级别不再请求，避免拿回一堆灰块。"""

    max_zoom: int = 19
    """最大可用级别。再放大时复用最高级瓦片，让画面糊一点而不是空一片。"""

    opacity: float = 1.0
    """整层不透明度。参考图层（路网、注记）要在影像之上半透明叠画。"""

    @property
    def cache_folder(self) -> str:
        """磁盘缓存目录名。带上网格后缀，避免换了坐标系还命中旧瓦片。"""
        return f"{self.key}-{self.grid.value}"

    def clamp_zoom(self, zoom: int) -> int:
        """把请求级别夹到该源真正可用的区间。"""
        return max(self.min_zoom, min(self.max_zoom, zoom))


# ---------------------------------------------------------------- 内置数据源

#: Esri 全球影像。模板里 y 在 x 前面，和该服务的路径一致。
ESRI_WORLD_IMAGERY = TileSource(
    key="esri-world-imagery",
    label="卫星影像（Esri）",
    url_template="https://server.arcgisonline.com/ArcGIS/rest/services/World_Imagery/MapServer/tile/{z}/{y}/{x}",
    attribution="影像 © Esri",
    grid=TileGrid.WGS84,
    min_zoom=0,
    max_zoom=19,
)

#: Esri 影像上叠的高速与主干道。只有编号，没有中文地名。
ESRI_TRANSPORTATION = TileSource(
    key="esri-transportation",
    label="路网参考层（Esri）",
    url_template=(
        "https://server.arcgisonline.com/ArcGIS/rest/services/Reference/World_Transportation/MapServer/tile/{z}/{y}/{x}"
    ),
    attribution="路网 © Esri",
    grid=TileGrid.WGS84,
    min_zoom=0,
    max_zoom=19,
    opacity=0.9,
)

#: OpenTopoMap：等高线 + 中英双语村名 + 河流流向。CC-BY-SA，必须署名。
OPENTOPOMAP = TileSource(
    key="opentopomap",
    label="地形图（OpenTopoMap）",
    url_template="https://tile.opentopomap.org/{z}/{x}/{y}.png",
    attribution="地图 © OpenStreetMap 贡献者，样式 © OpenTopoMap（CC-BY-SA）",
    grid=TileGrid.WGS84,
    min_zoom=0,
    max_zoom=17,
)

#: OpenStreetMap 标准图：路网最全，但没有等高线。
OPENSTREETMAP = TileSource(
    key="openstreetmap",
    label="路网图（OpenStreetMap）",
    url_template="https://tile.openstreetmap.org/{z}/{x}/{y}.png",
    attribution="地图 © OpenStreetMap 贡献者（ODbL）",
    grid=TileGrid.WGS84,
    min_zoom=0,
    max_zoom=19,
)

#: 高德影像。内容最全，但在 GCJ-02 网格上，必须纠偏。
AMAP_SATELLITE = TileSource(
    key="amap-satellite",
    label="卫星影像（高德，需纠偏）",
    url_template="https://webst01.is.autonavi.com/appmaptile?style=6&x={x}&y={y}&z={z}",
    attribution="影像 © 高德地图",
    grid=TileGrid.GCJ02,
    min_zoom=3,
    max_zoom=18,
)

#: 高德的透明注记层：中文路名、村名、POI。
AMAP_LABELS = TileSource(
    key="amap-labels",
    label="中文注记（高德，需纠偏）",
    url_template="https://webst01.is.autonavi.com/appmaptile?style=8&x={x}&y={y}&z={z}",
    attribution="注记 © 高德地图",
    grid=TileGrid.GCJ02,
    min_zoom=3,
    max_zoom=18,
)


def builtin_tile_sources() -> tuple[TileSource, ...]:
    """内置数据源，顺序即下拉框顺序：先完整底图，再叠加用的参考层。"""
    return (
        ESRI_WORLD_IMAGERY,
        OPENTOPOMAP,
        OPENSTREETMAP,
        AMAP_SATELLITE,
        ESRI_TRANSPORTATION,
        AMAP_LABELS,
    )


def default_tile_source() -> TileSource:
    """默认底图。影像最贴近奥维里的观感，且无需纠偏。"""
    return ESRI_WORLD_IMAGERY
