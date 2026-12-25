"""区域上下文（河流、道路、村庄）的统一数据模型。

导出渲染图时，除了项目自己的 ``.ovkml`` / ``.ovobj`` 要素，还需要叠一层"附近有什么"。
这一层统一叫**上下文**，来源可以是 OpenStreetMap（在线）、本地矢量底图，或将来接入的
其它数据。渲染器只认本模块的模型，不关心数据从哪来。

几何类型直接复用 :class:`~fx.features.map.infrastructure.ovital.model.GeometryKind` 与
:class:`~fx.features.map.infrastructure.ovital.model.MapPart`：它们已经是「点 / 折线 / 闭合环 + 经纬度顶点」
这个最通用的表达，另起一套只会让渲染器重复写一遍投影和绘制。
"""

from __future__ import annotations

from dataclasses import dataclass
from enum import Enum

from fx.features.map.infrastructure.ovital.model import GeometryKind, MapPart

__all__ = [
    "CategorySpec",
    "ContextBundle",
    "ContextCategory",
    "ContextFeature",
    "category_spec",
]


class ContextCategory(Enum):
    """上下文要素的类别。渲染样式与图例按类别区分，不按原始数据源的 tag。"""

    RIVER = "river"
    """常年河流，通常是面或粗线。"""

    STREAM = "stream"
    """溪流、沟渠，细线。"""

    HIGHWAY = "highway"
    """高速公路与快速路。"""

    NATIONAL = "national"
    """国道。"""

    PROVINCIAL = "provincial"
    """省道。"""

    ARTERIAL = "arterial"
    """未能分成国道或省道的干线。旧数据仍可能带着这个类别。"""

    COUNTY = "county"
    """县道。"""

    ROAD = "road"
    """乡村道路、居民点内部道路。"""

    RAILWAY = "railway"
    """铁路。"""

    VILLAGE = "village"
    """村庄、屯、居民点。"""

    TOWN = "town"
    """乡镇、街道、城区。"""


@dataclass(frozen=True, slots=True)
class CategorySpec:
    """
    一个类别的显示参数。

    ``width`` 为 0 表示该类只画名称、不画线（村庄、乡镇）。
    公路、河流有名字时由出图页标在线上；``label_font_px`` 只留给点状地名。
    """

    legend: str
    """图例里显示的中文名。"""

    color: str
    """``#rrggbb`` 线条或文字颜色。"""

    width: float
    """线宽，单位是导出图像素。"""

    dashed: bool = False
    """是否画虚线。铁路用。"""

    label_font_px: int = 0
    """名称文字的字号。0 表示不绘制名称。"""


_SPECS: dict[ContextCategory, CategorySpec] = {
    ContextCategory.RIVER: CategorySpec("河流", "#1565C0", 2.2),
    ContextCategory.STREAM: CategorySpec("溪流", "#42A5F5", 1.0),
    ContextCategory.HIGHWAY: CategorySpec("高速公路", "#E65100", 2.6),
    ContextCategory.NATIONAL: CategorySpec("国道", "#EF6C00", 1.8),
    ContextCategory.PROVINCIAL: CategorySpec("省道", "#F9A825", 1.6),
    ContextCategory.ARTERIAL: CategorySpec("国省道", "#EF6C00", 1.8),
    ContextCategory.COUNTY: CategorySpec("县道", "#8A8A8A", 1.3),
    ContextCategory.ROAD: CategorySpec("乡村道路", "#8D6E63", 1.0),
    ContextCategory.RAILWAY: CategorySpec("铁路", "#424242", 1.4, dashed=False),
    ContextCategory.VILLAGE: CategorySpec("村庄", "#4E342E", width=0.0, label_font_px=13),
    ContextCategory.TOWN: CategorySpec("乡镇", "#212121", width=0.0, label_font_px=16),
}


def category_spec(category: ContextCategory) -> CategorySpec:
    """取类别的显示参数。"""
    return _SPECS[category]


@dataclass(frozen=True, slots=True)
class ContextFeature:
    """一个上下文要素：类别、名称、若干段几何。顶点为 ``(经度, 纬度)``。"""

    id: str
    """数据源内的唯一标识。Overpass 用 ``way/123456`` 这种前缀加编号的形式。"""

    category: ContextCategory

    parts: tuple[MapPart, ...]
    """几何段。点类别只有一段 ``POINT``。"""

    name: str = ""
    """要素名称。乡村道路、部分溪流常为空。"""

    place: str = ""
    """原始 ``place`` 标签，如 ``city`` / ``town`` / ``village``。线要素为空。"""

    tunnel: bool = False
    """是否为隧道路段。隧道常有独立名称，图上不必逐条标出来。"""

    @property
    def label_anchor(self) -> tuple[float, float] | None:
        """
        标注锚点。

        点要素取第一个顶点；线、面要素取全部顶点的算术平均（顶点密集处等价于几何重心，
        比外接矩形中心更贴合弯曲的河道）。没有顶点时返回 ``None``。
        """
        for part in self.parts:
            if part.kind is GeometryKind.POINT and part.vertices:
                return part.vertices[0]
        total_lon = total_lat = 0.0
        count = 0
        for part in self.parts:
            for lon, lat in part.vertices:
                total_lon += lon
                total_lat += lat
                count += 1
        if count == 0:
            return None
        return total_lon / count, total_lat / count


@dataclass(frozen=True, slots=True)
class ContextBundle:
    """一块区域内的全部上下文要素。"""

    features: tuple[ContextFeature, ...]

    bounds: tuple[float, float, float, float] | None = None
    """``(最小经度, 最小纬度, 最大经度, 最大纬度)``。没有要素时为空。"""

    attribution: str = ""
    """图例角落里的数据来源说明。"""

    @property
    def is_empty(self) -> bool:
        """一个要素都没有。渲染器据此跳过整层，不算失败。"""
        return not self.features

    def by_category(self) -> dict[ContextCategory, list[ContextFeature]]:
        """按类别分组，供渲染器逐类配样式。"""
        grouped: dict[ContextCategory, list[ContextFeature]] = {}
        for feature in self.features:
            grouped.setdefault(feature.category, []).append(feature)
        return grouped

    def present_categories(self) -> list[ContextCategory]:
        """实际出现的类别，按 :class:`ContextCategory` 的声明顺序返回，图例直接用它。"""
        found = {feature.category for feature in self.features}
        return [category for category in ContextCategory if category in found]

    @staticmethod
    def empty(attribution: str = "") -> ContextBundle:
        """空结果。取不到数据时用它占位，渲染仍能继续。"""
        return ContextBundle(features=(), bounds=None, attribution=attribution)
