"""从 OpenStreetMap 拉取一块区域的上下文要素。

用 Overpass API 按**地理范围**查，而不是按瓦片。选范围查比按瓦片查更划算：
一次请求就拿全整张导出图需要的河流、道路、村庄，不会因为跨瓦片格线而丢要素。

## 为什么用 Overpass 而不是商业地图 API

* 数据是 ODbL，可以离线缓存、可以随图分发，导出物不必带商业授权约束。
* 按 tag 精确取我们需要的类别，不夹带无关 POI。
* 实测广元一块 ``0.16° × 0.14°`` 返回 1103 个要素，耗时十几秒，够用。

## 坐标系

Overpass 返回的坐标是 WGS84 经纬度，和线路、瓦片（非 GCJ-02 源）同一套，直接可用。
"""

from __future__ import annotations

import hashlib
import json
import math
import re
from collections.abc import Callable, Iterable
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from loguru import logger

from fx.paths import get_app_data_dir
from fx.features.map.infrastructure.map_context.model import (
    ContextBundle,
    ContextCategory,
    ContextFeature,
)
from fx.features.map.infrastructure.ovital.model import GeometryKind, MapPart

__all__ = [
    "OSM_ATTRIBUTION",
    "OverpassError",
    "build_overpass_query",
    "fetch_context",
    "context_display_name",
    "parse_overpass_payload",
    "refine_context_bundle",
    "route_refs_by_way",
    "tags_with_route_ref",
]

OSM_ATTRIBUTION = "河流/道路/村庄数据 © OpenStreetMap 贡献者（ODbL）"

_NETWORK_FAILED_NOTE = "周边要素获取失败（Overpass 服务不可用），本次只导出项目自身内容。"
"""取数失败时的说明。与"确实没有数据"区分开，便于上层给出不同提示。"""

_OFFLINE_NO_DATA_NOTE = (
    "未联网，且没有指定本地周边数据。"
    "可在导出设置里选一份 OSM 离线数据（.geojson），或在有网时导出一份缓存。"
)
"""完全离线且没有本地数据时的说明。"""


def _load_offline(offline_data: Path, bounds: tuple[float, float, float, float]) -> ContextBundle | None:
    """
    从本地数据取一块范围。取不到时返回 ``None`` 让调用方继续尝试别的来源。

    单独抽出来是为了把 ``offline`` 模块的导入放在函数内：它依赖
    ``overpass`` 里的分类函数，顶层互相 import 会成环。

    参数:
        offline_data: 数据文件路径。
        bounds: 经纬度范围。

    返回:
        有数据时返回 bundle；文件读不出来或该范围没有要素时返回 ``None``。
    """
    from fx.features.map.infrastructure.map_context.offline import load_offline_context

    try:
        bundle = load_offline_context(bounds, data_file=offline_data)
    except ValueError as exc:
        # 后缀不支持是用户选错文件，要让他看见原因。
        logger.warning("离线数据无法使用: {}", exc)
        return None
    if bundle.is_empty:
        logger.debug("本地离线数据里没有该范围的要素，继续尝试在线来源。")
        return None
    logger.info("周边要素来自本地数据: {} 个", len(bundle.features))
    return bundle

#: 默认 Overpass 端点。顺序按**实测可用性 + 数据完整性**排。
#:
#: 2026-11 实测（本机、四川广元区域）：
#:
#: ========================== ====== ==========================================
#: 端点                        响应    结论
#: ========================== ====== ==========================================
#: overpass-api.de            1.1s   502「at capacity」——限流常态，但数据最全
#: private.coffee            >10s    超时（负载低峰时可用）
#: kumi.systems              >10s    超时
#: osm.ch                     1.0s    **对中国区域任何查询都返回 0 要素**
#: ========================== ====== ==========================================
#:
#: ``osm.ch`` 是残缺镜像：响应快、JSON 合法、但连"任意 way 限制 5 个"都是空的。
#: 因此它排在最后，只作为兜底，且空结果会被判为"可能不全"继续试别的端点。
#:
#: 公共实例负载波动很大。可自建实例后替换这里，或改用本地矢量底图（见文档）。
DEFAULT_ENDPOINTS: tuple[str, ...] = (
    "https://overpass.kumi.systems/api/interpreter",
    "https://overpass.openstreetmap.fr/api/interpreter",
    "https://overpass.osm.jp/api/interpreter",
    "https://overpass-api.de/api/interpreter",
    "https://maps.mail.ru/osm/tools/overpass/api/interpreter",
    "https://overpass.private.coffee/api/interpreter",
)

#: 单个请求的超时。端点挂掉时要尽快换下一个，不能在一个超时上耗满 20 秒。
_REQUEST_TIMEOUT_S = 10.0

#: 一次查询的总时间预算（秒）。村庄和线路分开查，各自有一份预算。
_BUDGET_S = 18.0

#: 连续失败这么多次的端点，本次会话内排到最后再试。
#: 公共 Overpass 端点被限流是常态，但让它每次都排在第一个去撞墙毫无意义。
_DEMOTE_AFTER_FAILURES = 1

#: 本会话内各端点的失败计数。键是端点 URL，值是连续失败次数。
_endpoint_failures: dict[str, int] = {}

#: 最近一次真正返回过数据的端点。下一次查询先问它，少撞那些正在 502 的。
_preferred_endpoint: str | None = None

_MIN_BBOX_SPAN_DEG = 0.002
"""包围盒的最小边长（约 200 米）。退化成一个点时扩大到这个范围再查。"""

#: 每个类别对应一条 Overpass 选择语句的过滤表达式。
#: 顺序即查询顺序，也决定图例顺序。
_CATEGORY_FILTERS: tuple[tuple[ContextCategory, str], ...] = (
    (
        ContextCategory.RIVER,
        'way["waterway"="river"]',
    ),
    (
        ContextCategory.STREAM,
        'way["waterway"~"^(stream|canal|ditch|drain)$"]',
    ),
    (
        ContextCategory.HIGHWAY,
        'way["highway"~"^(motorway|motorway_link|trunk|trunk_link)$"]',
    ),
    (
        ContextCategory.ARTERIAL,
        'way["highway"~"^(primary|primary_link|secondary|secondary_link)$"]',
    ),
    (
        ContextCategory.COUNTY,
        'way["highway"~"^(tertiary|tertiary_link)$"]',
    ),
    (
        ContextCategory.ROAD,
        'way["highway"~"^(unclassified|residential|service|track|road)$"]',
    ),
    (
        ContextCategory.RAILWAY,
        'way["railway"~"^(rail|light_rail|subway|narrow_gauge)$"]',
    ),
    (
        ContextCategory.TOWN,
        'node["place"~"^(town|city|county)$"]',
    ),
    (
        ContextCategory.VILLAGE,
        'node["place"~"^(village|hamlet|isolated_dwellings|suburb)$"]',
    ),
)


class OverpassError(RuntimeError):
    """所有端点都没能返回可用数据。"""


@dataclass(frozen=True, slots=True)
class _Selection:
    """一次查询里的一条选择语句，以及它产出的类别。"""

    category: ContextCategory
    statement: str


def _expand_bbox(bounds: tuple[float, float, float, float]) -> tuple[float, float, float, float]:
    """
    把包围盒撑到可用的最小尺寸。

    单点地物（塔位）的宽高都是 0，直接查会得到空结果，也读不出周边信息。
    按 :data:`_MIN_BBOX_SPAN_DEG` 以中心为原点撑开。
    """
    min_lon, min_lat, max_lon, max_lat = bounds
    center_lon = (min_lon + max_lon) / 2
    center_lat = (min_lat + max_lat) / 2
    span_lon = max(max_lon - min_lon, _MIN_BBOX_SPAN_DEG)
    span_lat = max(max_lat - min_lat, _MIN_BBOX_SPAN_DEG)
    return (
        center_lon - span_lon / 2,
        center_lat - span_lat / 2,
        center_lon + span_lon / 2,
        center_lat + span_lat / 2,
    )


#: 国道、省道线路关系。路上常常不写 ref，编号只挂在关系上。
_ROUTE_RELATION_FILTER = 'relation["type"="route"]["ref"~"[GS][0-9]"]'

#: 新缓存带上这个标记。旧缓存没有线路关系，联网时要重新查。
_ROUTE_CACHE_KEY = "fx_route_relations"

#: 线路关系里算作主线的成员角色。站台、引导点不算。
_ROUTE_MEMBER_ROLES = frozenset({"", "forward", "backward"})

_ROUTE_NUMBER = re.compile(r"(?:^|[;/,|\s])([GS]\d+)", re.IGNORECASE)


def _append_route_relation_query(
    lines: list[str],
    bbox: str,
    categories: tuple[ContextCategory, ...] | None = None,
) -> None:
    """道路查询后面补线路关系。地名查询不加，避免把关系成员再拉一遍。"""
    if categories is not None:
        road_categories = {
            ContextCategory.HIGHWAY,
            ContextCategory.ARTERIAL,
            ContextCategory.COUNTY,
            ContextCategory.ROAD,
        }
        if not (set(categories) & road_categories):
            return
    lines.append(f"{_ROUTE_RELATION_FILTER}({bbox});")
    lines.append("out body;")


def build_overpass_query(bounds: tuple[float, float, float, float], *, timeout_s: int = 90) -> str:
    """
    生成 Overpass QL 查询串。

    每个类别单独一条语句，用 ``out geom;`` 让服务端把几何直接展开在 way 上，
    免去再发一次节点查询。

    参数:
        bounds: ``(最小经度, 最小纬度, 最大经度, 最大纬度)``。
        timeout_s: 服务端执行超时，写进查询头。

    返回:
        可直接 POST 的查询文本。
    """
    min_lon, min_lat, max_lon, max_lat = _expand_bbox(bounds)
    # Overpass 的 bbox 顺序是 (南, 西, 北, 东)。
    bbox = f"{min_lat:.6f},{min_lon:.6f},{max_lat:.6f},{max_lon:.6f}"
    lines = [f"[out:json][timeout:{timeout_s}];", "("]
    for selection in _selections():
        lines.append(f"  {selection.statement}({bbox});")
    lines.append(");")
    lines.append("out geom;")
    _append_route_relation_query(lines, bbox)
    return "\n".join(lines)


def _build_group_query(
    bounds: tuple[float, float, float, float],
    categories: tuple[ContextCategory, ...],
    *,
    timeout_s: int = 25,
) -> str:
    """只查给定类别。村庄和线路拆开，线路超时也不至于把地名一起丢掉。"""
    min_lon, min_lat, max_lon, max_lat = _expand_bbox(bounds)
    bbox = f"{min_lat:.6f},{min_lon:.6f},{max_lat:.6f},{max_lon:.6f}"
    wanted = set(categories)
    lines = [f"[out:json][timeout:{timeout_s}];", "("]
    for selection in _selections():
        if selection.category not in wanted:
            continue
        lines.append(f"  {selection.statement}({bbox});")
    lines.append(");")
    lines.append("out geom;")
    _append_route_relation_query(lines, bbox, categories)
    return "\n".join(lines)


def _selections() -> tuple[_Selection, ...]:
    """把类别过滤表展开成选择语句列表。"""
    return tuple(_Selection(category, statement) for category, statement in _CATEGORY_FILTERS)


def _tag_is_tunnel(tags: dict[str, Any]) -> bool:
    """OSM ``tunnel`` 标签是否表示隧道路段。``no`` / 空不算。"""
    value = str(tags.get("tunnel", "")).strip().lower()
    return bool(value) and value not in {"no", "false", "0"}


_NATIONAL_REF = re.compile(r"(?:^|[;/,|\s])G\d", re.IGNORECASE)
_PROVINCIAL_REF = re.compile(r"(?:^|[;/,|\s])S\d", re.IGNORECASE)
_G_NUMBER = re.compile(r"(?:^|[;/,|\s])(G\d+)", re.IGNORECASE)
_S_NUMBER = re.compile(r"(?:^|[;/,|\s])(S\d+)", re.IGNORECASE)


def context_display_name(category: ContextCategory, tags: dict[str, Any]) -> str:
    """
    上下文要素写在图上的名字。

    国道、省道只写 ``G`` / ``S`` 编号。同一条路进城后常另有江南大道、滨江路
    这类城区路名，写出来会把国道省道看成城市街道。没有编号、只在名称里写了
    国道或省道时，才保留原名。其它类别仍优先中文名，其次通用名，最后编号。
    """
    ref = str(tags.get("ref", "") or "")
    local = str(tags.get("name:zh") or tags.get("name") or "").strip()
    if category is ContextCategory.NATIONAL:
        match = _G_NUMBER.search(ref)
        if match:
            return match.group(1).upper()
        return local if "国道" in local else ""
    if category is ContextCategory.PROVINCIAL:
        match = _S_NUMBER.search(ref)
        if match:
            return match.group(1).upper()
        return local if "省道" in local else ""
    if local:
        return local
    return ref.strip()


def route_refs_by_way(elements: Iterable[dict[str, Any]]) -> dict[int, str]:
    """
    从线路关系得到每条道路的 G/S 编号。

    同一条路同时属于国道和省道时留国道。站台一类成员不收。
    """
    found: dict[int, str] = {}
    for element in elements:
        if element.get("type") != "relation":
            continue
        tags = element.get("tags") or {}
        if str(tags.get("type") or "") != "route":
            continue
        match = _ROUTE_NUMBER.search(str(tags.get("ref") or ""))
        if match is None:
            continue
        route_ref = match.group(1).upper()
        for member in element.get("members") or []:
            if member.get("type") != "way":
                continue
            if str(member.get("role") or "") not in _ROUTE_MEMBER_ROLES:
                continue
            way_id = member.get("ref")
            if way_id is None:
                continue
            key = int(way_id)
            previous = found.get(key)
            if previous is None or (previous.startswith("S") and route_ref.startswith("G")):
                found[key] = route_ref
    return found


def tags_with_route_ref(element: dict[str, Any], route_refs: dict[int, str]) -> dict[str, Any]:
    """路上没有 G/S 编号时，补上它所属线路关系的编号。"""
    tags = dict(element.get("tags") or {})
    if element.get("type") != "way":
        return tags
    way_ref = str(tags.get("ref") or "")
    if _NATIONAL_REF.search(way_ref) or _PROVINCIAL_REF.search(way_ref):
        return tags
    way_id = element.get("id")
    if way_id is None:
        return tags
    route_ref = route_refs.get(int(way_id))
    if route_ref:
        tags["ref"] = route_ref
    return tags


def _national_or_provincial(tags: dict[str, Any], highway: str) -> ContextCategory:
    """
    把干线收成国道或省道。

    优先看编号：``G`` 开头是国道，``S`` 开头是省道，``X`` 开头是县道。
    没有这些编号时，主次干路收到县道，避免城区道路被画成省道。
    """
    ref = str(tags.get("ref", "") or "")
    name = str(tags.get("name", "") or "")
    # 同时带 G 和 S 时按国道收。城区干线常把两条编号写在一起。
    if _NATIONAL_REF.search(ref) or "国道" in name:
        return ContextCategory.NATIONAL
    if _PROVINCIAL_REF.search(ref) or "省道" in name:
        return ContextCategory.PROVINCIAL
    if re.search(r"(?:^|[;/,|\s])X\d", ref, re.IGNORECASE) or "县道" in name:
        return ContextCategory.COUNTY
    # 没有 G/S 编号的主次干路多半是城区道路，不能直接算进国道或省道。
    return ContextCategory.COUNTY


def _category_of(element: dict[str, Any]) -> ContextCategory | None:
    """
    按 tag 判断要素属于哪个类别。

    Overpass 的 ``out geom`` 结果不告诉我们"这条 way 是被哪条语句选中的"，
    因此需要自己按 tag 反推。顺序与 :data:`_CATEGORY_FILTERS` 一致，
    保证同一条 way 同时满足多个正则时归到更具体的类别（river 优先于 stream）。
    """
    tags = element.get("tags") or {}
    if element.get("type") == "node":
        place = tags.get("place", "")
        if place in {"town", "city", "county"}:
            return ContextCategory.TOWN
        if place in {"village", "hamlet", "isolated_dwellings", "suburb"}:
            return ContextCategory.VILLAGE
        return None
    waterway = tags.get("waterway", "")
    if waterway == "river":
        return ContextCategory.RIVER
    if waterway in {"stream", "canal", "ditch", "drain"}:
        return ContextCategory.STREAM
    railway = tags.get("railway", "")
    if railway in {"rail", "light_rail", "subway", "narrow_gauge"}:
        return ContextCategory.RAILWAY
    highway = tags.get("highway", "")
    if highway in {"motorway", "motorway_link"}:
        return ContextCategory.HIGHWAY
    if highway in {
        "trunk",
        "trunk_link",
        "primary",
        "primary_link",
        "secondary",
        "secondary_link",
    }:
        classified = _national_or_provincial(tags, highway)
        if classified is not ContextCategory.COUNTY:
            return classified
        # 没有 G/S/X 编号的 trunk 多半是城区快速路或大道，不能画进高速公路。
        return classified
    if highway in {"tertiary", "tertiary_link"}:
        return ContextCategory.COUNTY
    if highway in {"unclassified", "residential", "service", "track", "road"}:
        return ContextCategory.ROAD
    return None


def _element_geometry(element: dict[str, Any]) -> MapPart | None:
    """
    把一个 Overpass 要素转成 :class:`MapPart`。

    ``out geom`` 把节点坐标直接放在 ``geometry`` 数组里，元素形如
    ``{"lat": 32.4, "lon": 105.8}``。节点要素自己在顶层有 ``lat`` / ``lon``。
    少于两个顶点的折线视为脏数据丢弃。
    """
    element_type = element.get("type")
    if element_type == "node":
        lat = element.get("lat")
        lon = element.get("lon")
        if lat is None or lon is None:
            return None
        return MapPart(GeometryKind.POINT, ((float(lon), float(lat)),))
    geometry = element.get("geometry")
    if not geometry:
        return None
    vertices = tuple(
        (float(node["lon"]), float(node["lat"]))
        for node in geometry
        if node.get("lon") is not None and node.get("lat") is not None
    )
    if len(vertices) < 2:
        return None
    closed = vertices[0] == vertices[-1] and len(vertices) >= 4
    kind = GeometryKind.RING if closed else GeometryKind.LINE
    return MapPart(kind, vertices)


def _merge_parts(parts: Iterable[MapPart]) -> tuple[MapPart, ...]:
    """把同一条 way 的多个几何段收成一串，便于一个要素只画一次标注。"""
    return tuple(parts)


def parse_overpass_payload(payload: dict[str, Any]) -> ContextBundle:
    """
    把 Overpass 的 JSON 结果转成 :class:`ContextBundle`。

    不认识 tag 的要素直接跳过；几何退化的也跳过。宁可少画，不要画错。

    参数:
        payload: ``overpass`` 返回的完整 JSON 对象。

    返回:
        按类别归好的上下文。一个要素都没解析出来时返回空 bundle。
    """
    elements = payload.get("elements") or []
    route_refs = route_refs_by_way(element for element in elements if isinstance(element, dict))
    features: dict[str, ContextFeature] = {}
    min_lon = min_lat = max_lon = max_lat = None

    for element in elements:
        if not isinstance(element, dict):
            continue
        tags = tags_with_route_ref(element, route_refs)
        classified = dict(element)
        classified["tags"] = tags
        category = _category_of(classified)
        if category is None:
            continue
        geometry = _element_geometry(element)
        if geometry is None:
            continue
        element_type = element.get("type", "way")
        element_id = element.get("id")
        feature_id = f"{element_type}/{element_id}"
        name = context_display_name(category, tags)
        place = str(tags.get("place") or "")
        tunnel = _tag_is_tunnel(tags)
        existing = features.get(feature_id)
        if existing is None:
            features[feature_id] = ContextFeature(
                id=feature_id,
                category=category,
                parts=(geometry,),
                name=str(name),
                place=place,
                tunnel=tunnel,
            )
        else:
            merged = ContextFeature(
                id=existing.id,
                category=existing.category,
                parts=_merge_parts((*existing.parts, geometry)),
                name=existing.name or str(name),
                place=existing.place or place,
                tunnel=existing.tunnel or tunnel,
            )
            features[feature_id] = merged
        for lon, lat in geometry.vertices:
            min_lon = lon if min_lon is None else min(min_lon, lon)
            max_lon = lon if max_lon is None else max(max_lon, lon)
            min_lat = lat if min_lat is None else min(min_lat, lat)
            max_lat = lat if max_lat is None else max(max_lat, lat)

    bounds = None
    if min_lon is not None and min_lat is not None and max_lon is not None and max_lat is not None:
        bounds = (min_lon, min_lat, max_lon, max_lat)
    ordered = tuple(sorted(features.values(), key=lambda item: item.id))
    return refine_context_bundle(
        ContextBundle(features=ordered, bounds=bounds, attribution=OSM_ATTRIBUTION)
    )


_SHORT_RIVER_M = 400.0
"""无名或短于这个长度的河道降到溪流，避免碎河道铺满施工图。"""

_JOIN_EPS_DEG = 1.5e-5
"""端点相接的判定，大约 1.5 米。"""

_ROAD_JOIN_M = 70.0
"""同名公路顺向断开时允许接上的最大缺口。横向错开的上下行车道不能按这个距离硬接。"""

_ROAD_JOIN_ALONG = 0.75
"""缺口方向要顺着路走。小于这个值说明是横向错位，接上会折出凸起。"""

def refine_context_bundle(bundle: ContextBundle) -> ContextBundle:
    """
    把解析结果收成适合施工图的分级。

    河流先按等级收一遍：有主干河时，短支流降到溪流层，图上只留主干。
    无名或过短的河道同样降级。最后把同名同类别、端点相接的公路和铁路拼成一条，
    避免省道在图上一段一段断开。
    """
    refined = tuple(_demote_minor_river(feature) for feature in bundle.features)
    joined = _join_connected_lines(refined)
    ranked = _rank_rivers(joined)
    return ContextBundle(features=ranked, bounds=bundle.bounds, attribution=bundle.attribution)


#: 主干河至少要这么长。短于它的一律按支流处理。
_MAJOR_RIVER_M = 3000.0


def _rank_rivers(features: tuple[ContextFeature, ...]) -> tuple[ContextFeature, ...]:
    """
    河流按等级只留主干。

    有名称且足够长的河视为主干：它们全部留下，其余无名短支流降到溪流。
    一条主干都没有时，至少留下最长的那条，避免整层空白。

    没有主干河、也没有任何河留在河流层时，把最长的那条从溪流提回来。
    """
    rivers = [f for f in features if f.category is ContextCategory.RIVER]
    streams = [f for f in features if f.category is ContextCategory.STREAM]
    if not rivers:
        if not streams:
            return features
        longest = max(streams, key=_feature_length_m)
        return tuple(
            ContextFeature(
                id=feature.id,
                category=ContextCategory.RIVER,
                parts=feature.parts,
                name=feature.name,
                place=feature.place,
                tunnel=feature.tunnel,
            )
            if feature.id == longest.id
            else feature
            for feature in features
        )
    if len(rivers) == 1:
        return features
    lengths = {id(f): _feature_length_m(f) for f in rivers}
    majors = [
        f for f in rivers if f.name.strip() and lengths[id(f)] >= _MAJOR_RIVER_M
    ]
    if majors:
        keep = {id(f) for f in majors}
    else:
        longest = max(rivers, key=lambda f: lengths[id(f)])
        keep = {id(longest)}
    keep = _keep_main_river_stem(rivers, keep, lengths)
    demoted = {id(f) for f in rivers if id(f) not in keep}
    if not demoted:
        return features
    result: list[ContextFeature] = []
    for feature in features:
        if id(feature) in demoted:
            result.append(
                ContextFeature(
                    id=feature.id,
                    category=ContextCategory.STREAM,
                    parts=feature.parts,
                    name=feature.name,
                    place=feature.place,
                    tunnel=feature.tunnel,
                )
            )
            continue
        result.append(feature)
    return tuple(result)


def _keep_main_river_stem(
    rivers: list[ContextFeature],
    keep: set[int],
    lengths: dict[int, float],
) -> set[int]:
    """多条主干并存时只留总长最大的那条河名，其余改到溪流层。"""
    kept = [feature for feature in rivers if id(feature) in keep]
    named = [feature for feature in kept if feature.name.strip()]
    if len({feature.name.strip() for feature in named}) <= 1:
        return keep
    totals: dict[str, float] = {}
    for feature in named:
        name = feature.name.strip()
        totals[name] = totals.get(name, 0.0) + lengths[id(feature)]
    winner = max(totals, key=totals.get)
    return {id(feature) for feature in kept if feature.name.strip() == winner}


def _demote_minor_river(feature: ContextFeature) -> ContextFeature:
    """主干河流留下；无名或过短的河道改到溪流层。"""
    if feature.category is not ContextCategory.RIVER:
        return feature
    if feature.name.strip() and _feature_length_m(feature) >= _SHORT_RIVER_M:
        return feature
    return ContextFeature(
        id=feature.id,
        category=ContextCategory.STREAM,
        parts=feature.parts,
        name=feature.name,
        place=feature.place,
        tunnel=feature.tunnel,
    )


def _feature_length_m(feature: ContextFeature) -> float:
    """折线长度，单位米。点要素长度为 0。"""
    total = 0.0
    for part in feature.parts:
        vertices = part.vertices
        for start, end in zip(vertices, vertices[1:]):
            total += _haversine_m(start, end)
    return total


def _haversine_m(start: tuple[float, float], end: tuple[float, float]) -> float:
    """两经纬度点之间的球面距离。"""
    lon1, lat1 = math.radians(start[0]), math.radians(start[1])
    lon2, lat2 = math.radians(end[0]), math.radians(end[1])
    dlon = lon2 - lon1
    dlat = lat2 - lat1
    hav = math.sin(dlat / 2) ** 2 + math.cos(lat1) * math.cos(lat2) * math.sin(dlon / 2) ** 2
    return 6371000.0 * 2 * math.asin(min(1.0, math.sqrt(hav)))


def _join_connected_lines(features: tuple[ContextFeature, ...]) -> tuple[ContextFeature, ...]:
    """同名、同类、端点相接的线拼成一条。高速公路的无名碎段也按端点接上。"""
    joinable = {
        ContextCategory.HIGHWAY,
        ContextCategory.NATIONAL,
        ContextCategory.PROVINCIAL,
        ContextCategory.COUNTY,
        ContextCategory.RAILWAY,
        ContextCategory.RIVER,
    }
    kept: list[ContextFeature] = []
    groups: dict[tuple[ContextCategory, str], list[ContextFeature]] = {}
    unnamed_highways: list[ContextFeature] = []
    for feature in features:
        name = feature.name.strip()
        if feature.category is ContextCategory.HIGHWAY and not name:
            unnamed_highways.append(feature)
            continue
        if feature.category not in joinable or not name:
            kept.append(feature)
            continue
        groups.setdefault((feature.category, name), []).append(feature)
    for group in groups.values():
        joined_group = _join_group(group)
        if group and group[0].category in {
            ContextCategory.HIGHWAY,
            ContextCategory.NATIONAL,
            ContextCategory.PROVINCIAL,
        }:
            joined_group = _join_group(joined_group, loose=True)
        kept.extend(joined_group)
    kept = _attach_unnamed_highways(kept, unnamed_highways)
    return tuple(sorted(kept, key=lambda item: item.id))


def _attach_unnamed_highways(
    features: list[ContextFeature],
    unnamed: list[ContextFeature],
) -> list[ContextFeature]:
    """
    把高速公路的无名碎段接到已有高速上。

    OSM 常把匝道、立交拆成没有名称的短 way。只有顺着主线端点接上的碎段才并进高速。
    贴在主线中段的匝道丢掉，避免图上冒出小支点。接不上的无名段也不再单独画成高速。
    """
    if not unnamed:
        return features
    highways = [feature for feature in features if feature.category is ContextCategory.HIGHWAY]
    highways.sort(key=lambda feature: (0 if feature.name.strip() else 1, feature.id))
    others = [feature for feature in features if feature.category is not ContextCategory.HIGHWAY]
    pending = list(unnamed)
    changed = True
    while changed and pending:
        changed = False
        next_pending: list[ContextFeature] = []
        for fragment in pending:
            attached = False
            for index, highway in enumerate(highways):
                if not highway.name.strip():
                    continue
                joined = _join_feature_parts(highway, fragment)
                if joined is None:
                    joined = _join_feature_parts_loose(highway, fragment)
                if joined is None:
                    continue
                highways[index] = joined
                attached = True
                changed = True
                break
            if not attached:
                next_pending.append(fragment)
        pending = next_pending
    return others + highways


def _join_feature_parts(host: ContextFeature, fragment: ContextFeature) -> ContextFeature | None:
    """两段线能接上时，返回拼好的要素；名称沿用已有名称。"""
    host_parts = [list(part.vertices) for part in host.parts if part.kind is not GeometryKind.POINT]
    frag_parts = [list(part.vertices) for part in fragment.parts if part.kind is not GeometryKind.POINT]
    if not host_parts or not frag_parts:
        return None
    for host_index, host_vertices in enumerate(host_parts):
        for frag_vertices in frag_parts:
            joined = _join_vertices(host_vertices, frag_vertices)
            if joined is None:
                continue
            new_parts = list(host.parts)
            new_parts[host_index] = MapPart(GeometryKind.LINE, tuple(joined))
            return ContextFeature(
                id=host.id,
                category=host.category,
                parts=tuple(new_parts),
                name=host.name or fragment.name,
                place=host.place,
                tunnel=host.tunnel and fragment.tunnel,
            )
    return None


def _join_feature_parts_loose(host: ContextFeature, fragment: ContextFeature) -> ContextFeature | None:
    """无名碎段顺着主线端点、缺口不大时，收成同一条高速。"""
    host_parts = [list(part.vertices) for part in host.parts if part.kind is not GeometryKind.POINT]
    frag_parts = [list(part.vertices) for part in fragment.parts if part.kind is not GeometryKind.POINT]
    if not host_parts or not frag_parts:
        return None
    for host_index, host_vertices in enumerate(host_parts):
        for frag_vertices in frag_parts:
            joined = _join_vertices(host_vertices, frag_vertices, loose=True)
            if joined is None:
                continue
            new_parts = list(host.parts)
            new_parts[host_index] = MapPart(GeometryKind.LINE, tuple(joined))
            return ContextFeature(
                id=host.id,
                category=host.category,
                parts=tuple(new_parts),
                name=host.name or fragment.name,
                place=host.place,
                tunnel=host.tunnel and fragment.tunnel,
            )
    return None


def _join_group(group: list[ContextFeature], *, loose: bool = False) -> list[ContextFeature]:
    """把一组同名线按端点拼接。拼不上的仍各自保留。"""
    chains: list[list[tuple[float, float]]] = []
    tunnels: list[bool] = []
    ids: list[str] = []
    for feature in group:
        for part in feature.parts:
            if part.kind is GeometryKind.POINT or len(part.vertices) < 2:
                continue
            chains.append(list(part.vertices))
            tunnels.append(feature.tunnel)
            ids.append(feature.id)
    merged = True
    while merged and len(chains) > 1:
        merged = False
        for i in range(len(chains)):
            for j in range(i + 1, len(chains)):
                joined = _join_vertices(chains[i], chains[j], loose=loose)
                if joined is None:
                    continue
                chains[i] = joined
                # 只有整段都是隧道才继续当隧道。主线里夹一小段隧道时，路名还要留下。
                tunnels[i] = tunnels[i] and tunnels[j]
                del chains[j]
                del tunnels[j]
                del ids[j]
                merged = True
                break
            if merged:
                break
    sample = group[0]
    result: list[ContextFeature] = []
    for index, vertices in enumerate(chains):
        result.append(
            ContextFeature(
                id=ids[index],
                category=sample.category,
                parts=(MapPart(GeometryKind.LINE, tuple(vertices)),),
                name=sample.name,
                place=sample.place,
                tunnel=tunnels[index],
            )
        )
    return result or group


def _join_vertices(
    left: list[tuple[float, float]],
    right: list[tuple[float, float]],
    *,
    loose: bool = False,
) -> list[tuple[float, float]] | None:
    """两段线端点靠近时接成一串。接不上返回 ``None``。"""
    if _near(left[-1], right[0]) or (loose and _collinear_gap(left, right, left_end=True, right_end=False)):
        return left + right[1:] if _near(left[-1], right[0]) else left + right
    if _near(left[-1], right[-1]) or (loose and _collinear_gap(left, right, left_end=True, right_end=True)):
        return left + list(reversed(right[:-1])) if _near(left[-1], right[-1]) else left + list(reversed(right))
    if _near(left[0], right[-1]) or (loose and _collinear_gap(left, right, left_end=False, right_end=True)):
        return right + left[1:] if _near(left[0], right[-1]) else right + left
    if _near(left[0], right[0]) or (loose and _collinear_gap(left, right, left_end=False, right_end=False)):
        return list(reversed(right)) + left[1:] if _near(left[0], right[0]) else list(reversed(right)) + left
    return None


def _collinear_gap(
    left: list[tuple[float, float]],
    right: list[tuple[float, float]],
    *,
    left_end: bool,
    right_end: bool,
) -> bool:
    """两段同名路是否只是顺向断开了一小截，而不是上下行横向错开。"""
    if len(left) < 2 or len(right) < 2:
        return False
    left_point = left[-1] if left_end else left[0]
    left_prev = left[-2] if left_end else left[1]
    right_point = right[-1] if right_end else right[0]
    right_next = right[-2] if right_end else right[1]
    gap = _haversine_m(left_point, right_point)
    if gap <= 1.5 or gap > _ROAD_JOIN_M:
        return False
    left_heading = _heading(left_prev, left_point) if left_end else _heading(left_point, left_prev)
    right_heading = _heading(right_next, right_point) if right_end else _heading(right_point, right_next)
    # OSM 常把同一条路的两段按相反方向数字化。方向相反但都顺着缺口，仍应接上。
    if abs(_dot(left_heading, right_heading)) < _ROAD_JOIN_ALONG:
        return False
    connector = _heading(left_point, right_point)
    return abs(_dot(left_heading, connector)) >= _ROAD_JOIN_ALONG


def _heading(start: tuple[float, float], end: tuple[float, float]) -> tuple[float, float]:
    """端点附近的方向。长度为零时返回零向量。"""
    dx = end[0] - start[0]
    dy = end[1] - start[1]
    length = math.hypot(dx, dy)
    if length <= 0:
        return (0.0, 0.0)
    return (dx / length, dy / length)


def _dot(left: tuple[float, float], right: tuple[float, float]) -> float:
    """两个方向的相近程度。"""
    return left[0] * right[0] + left[1] * right[1]


def _near(left: tuple[float, float], right: tuple[float, float]) -> bool:
    """两个端点是否可以视为相接。"""
    return abs(left[0] - right[0]) <= _JOIN_EPS_DEG and abs(left[1] - right[1]) <= _JOIN_EPS_DEG


# ------------------------------------------------------------------ 网络与缓存


def _ordered_endpoints(endpoints: Iterable[str]) -> list[str]:
    """
    按"本次会话内还可靠"排序：没失败过的在前，失败过的挪到最后。

    这样第一次遇到 502 会换端点；再次导出时直接跳过那个已知失效的，
    不必每次都先撞一次墙再降级。

    参数:
        endpoints: 候选端点，保持调用方给的顺序作为同组内的次序。

    返回:
        排好序的端点列表。
    """
    candidates = list(dict.fromkeys(endpoints))
    healthy = [url for url in candidates if _endpoint_failures.get(url, 0) < _DEMOTE_AFTER_FAILURES]
    degraded = [url for url in candidates if _endpoint_failures.get(url, 0) >= _DEMOTE_AFTER_FAILURES]
    if _preferred_endpoint in healthy:
        healthy.remove(_preferred_endpoint)
        healthy.insert(0, _preferred_endpoint)
    # 降级组里失败次数少的排前面
    degraded.sort(key=lambda url: _endpoint_failures.get(url, 0))
    return healthy + degraded


def reset_endpoint_health() -> None:
    """
    清空端点健康记录。

    测试用。生产流程里不需要调——失败的端点会随着成功一次自动恢复。
    """
    global _preferred_endpoint
    _endpoint_failures.clear()
    _preferred_endpoint = None


def _request_overpass(
    query: str,
    *,
    endpoints: Iterable[str],
    require_data: bool = True,
    budget_s: float | None = None,
    should_stop=None,
) -> dict[str, Any] | None:
    """
    依次尝试各端点，返回第一个**真正拿到数据**的结果。

    用标准库 ``urllib`` 而不引入 ``requests``：整个项目只用 ``urllib`` 发外部请求，
    少一个运行时依赖。

    ## 日志级别

    单个端点失败**不记 WARNING**。公共 Overpass 端点被限流时返回 502 是常态，
    而我们本来就有多端点轮询兜底。把中间失败记成 WARNING，用户每次导出都会
    看到一屏红字警告，误以为功能坏了——实际上图出得好好的。

    * 中间失败：``DEBUG``（排查时才需要）
    * 全部失败：``WARNING``（这才是真的取不到数据）

    ## 为什么空结果也要判为失败

    实测发现 ``overpass.osm.ch`` 对中国区域**任何查询都返回合法空 JSON**
    （连"任意 way 限制 5 个"都是 0 要素）。它响应快、格式正确、但不是数据。

    如果把它当成功，用户导出图上会静悄悄地少掉整层河流道路，而没有任何提示。
    因此 ``require_data`` 为真时，空结果也换下一个端点；全都给空才接受空。

    参数:
        query: Overpass QL 查询串。
        endpoints: 候选端点。
        require_data: 是否把"合法但为空"视为该端点不可用。

    返回:
        解析后的 JSON。全部失败时返回 ``None``。
    """
    import time
    import urllib.error
    import urllib.parse
    import urllib.request

    global _preferred_endpoint
    body = urllib.parse.urlencode({"data": query}).encode("utf-8")
    headers = {"User-Agent": "fx-map-context/1.0"}
    failures: list[str] = []
    empty_endpoints: list[str] = []
    deadline = time.monotonic() + (_BUDGET_S if budget_s is None else budget_s)

    for endpoint in _ordered_endpoints(endpoints):
        if should_stop is not None and should_stop():
            return None
        remaining = deadline - time.monotonic()
        if remaining <= 1.0:
            failures.append(f"{endpoint} (放弃：总耗时已超过 {_BUDGET_S:.0f}s 预算)")
            break
        try:
            request = urllib.request.Request(endpoint, data=body, headers=headers)
            with urllib.request.urlopen(request, timeout=min(_REQUEST_TIMEOUT_S, remaining)) as response:
                raw = response.read()
            if should_stop is not None and should_stop():
                return None
            payload = _decode_payload(raw, endpoint)
        except Exception as exc:  # noqa: BLE001 - 端点故障形态很多，统一降级到下一个
            _endpoint_failures[endpoint] = _endpoint_failures.get(endpoint, 0) + 1
            failures.append(f"{endpoint} ({type(exc).__name__}: {exc})")
            logger.debug(f"Overpass 端点不可用，换下一个: {endpoint} ({type(exc).__name__}: {exc})")
            continue

        elements = payload.get("elements")
        if require_data and not elements:
            # 合法但是空。可能是残缺镜像（实测 osm.ch 对中国区域永远返回空），
            # 也可能是这块地方真没要素。先记下，继续试别的端点。
            empty_endpoints.append(endpoint)
            logger.debug(f"Overpass 端点返回空结果，可能数据不全，换下一个: {endpoint}")
            continue

        _endpoint_failures.pop(endpoint, None)
        _preferred_endpoint = endpoint
        if failures:
            logger.debug(f"Overpass 第 {len(failures) + 1} 个端点成功（前 {len(failures)} 个失败）")
        return payload

    if empty_endpoints:
        # 有端点答复"空"，但没有任何端点真正给过数据，而且还有端点直接失败了。
        # 这时不能断言"这块区域没要素"——很可能是残缺镜像 + 服务过载同时发生。
        # 返回 None 让调用方知道"这次没取到"，而不是"这里什么都没有"。
        if failures:
            logger.warning(
                f"Overpass 端点均未返回数据（{len(empty_endpoints)} 个端点答复为空，{len(failures)} 个端点失败），"
                "无法确认该区域是否真的没有周边要素"
            )
            return None
        # 所有端点都一致答复为空 —— 这可以相信。
        logger.info("所有 Overpass 端点都返回空结果，该区域确实没有相关要素。")
        return {"version": 0.6, "elements": []}

    if failures:
        logger.warning("全部 Overpass 端点都失败了，本次不获取周边要素：" + "；".join(failures))
    return None


def _decode_payload(raw: bytes, endpoint: str) -> dict[str, Any]:
    """
    解析端点返回的内容，并区分"真空结果"与"服务端报错"。

    这一步是必须的：公共实例超载时返回的往往是 **HTML 错误页**，而不是 JSON。
    如果直接把 ``json.loads`` 的异常吞掉并降级到下一个端点，最终会得到
    "0 个要素"的空结果——用户以为那块地方真的没有河流和道路，
    导出图上静悄悄地少了一层，没有任何提示。这是最坏的失败模式。

    参数:
        raw: 响应正文。
        endpoint: 端点地址，用于日志定位。

    返回:
        解析后的 JSON 对象。

    异常:
        ValueError: 返回内容不是 JSON，或者 JSON 里带 ``remark``（Overpass 用它报错）。
    """
    if not raw:
        raise ValueError("端点返回空响应")
    # 快速识别 HTML：超载页面可能以 <?xml 声明开头，所以两种开头都要查。
    head = raw[:512].lstrip().lower()
    if head.startswith((b"<!doctype", b"<html")) or b"<!doctype html" in head:
        raise ValueError("端点返回 HTML 错误页（服务端过载），不是数据")
    try:
        payload = json.loads(raw)
    except ValueError as exc:
        raise ValueError(f"端点返回内容不是 JSON（前 80 字节：{raw[:80]!r}）") from exc
    if not isinstance(payload, dict):
        # 统一用 ValueError：调用方只按"这个端点不可用"降级，不区分异常类型。
        # 混用 TypeError 会让错误处理分散到两处，没有收益。
        raise ValueError(  # noqa: TRY004
            f"端点返回的 JSON 顶层不是对象：{type(payload).__name__}"
        )
    # Overpass 用 remark 报告"超时""查询过多"这类业务错误，此时 HTTP 仍是 200。
    remark = payload.get("remark")
    if remark and "elements" not in payload:
        raise ValueError(f"端点报告错误：{remark}")
    return payload


def _cache_path(bounds: tuple[float, float, float, float]) -> Path:
    """
    缓存文件路径。

    键用规范化后的包围盒（6 位小数，约 0.1 米精度）做 SHA-1，
    同一区域重复导出直接命中，不重复打服务端。
    """
    min_lon, min_lat, max_lon, max_lat = _expand_bbox(bounds)
    key = f"{min_lon:.6f},{min_lat:.6f},{max_lon:.6f},{max_lat:.6f}"
    digest = hashlib.sha1(key.encode("utf-8")).hexdigest()[:16]
    return get_app_data_dir() / "map-context" / f"{digest}.json"


def _read_cache_payload(path: Path) -> dict[str, Any] | None:
    """读出缓存 JSON。文件损坏时当作没命中。"""
    if not path.is_file():
        return None
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    return payload if isinstance(payload, dict) else None


def _read_cache(path: Path) -> ContextBundle | None:
    """读磁盘缓存。文件损坏时当作没命中。"""
    payload = _read_cache_payload(path)
    if payload is None:
        return None
    return parse_overpass_payload(payload)


_CACHE_INDEX_NAME = "index.json"
_FX_BOUNDS_RE = re.compile(
    r'"fx_bounds"\s*:\s*\[\s*([-+0-9.eE]+)\s*,\s*([-+0-9.eE]+)\s*,\s*([-+0-9.eE]+)\s*,\s*([-+0-9.eE]+)\s*\]'
)


def _cache_dir() -> Path:
    return get_app_data_dir() / "map-context"


def _load_cache_index() -> dict[str, Any]:
    path = _cache_dir() / _CACHE_INDEX_NAME
    if not path.is_file():
        return {}
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return payload if isinstance(payload, dict) else {}


def _save_cache_index(index: dict[str, Any]) -> None:
    path = _cache_dir() / _CACHE_INDEX_NAME
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(index, ensure_ascii=False), encoding="utf-8")
    except OSError as exc:
        logger.warning("写入地图上下文缓存索引失败 {}: {}", path, exc)


def _peek_cache_meta(path: Path) -> tuple[tuple[float, float, float, float] | None, bool]:
    """只读文件尾部的查询范围和线路标记，避免为了判断覆盖而解析整份缓存。"""
    try:
        size = path.stat().st_size
        with path.open("rb") as handle:
            if size > 8192:
                handle.seek(size - 8192)
            tail = handle.read().decode("utf-8", errors="ignore")
    except OSError:
        return None, False
    matched = _FX_BOUNDS_RE.search(tail)
    bounds = None
    if matched is not None:
        west, south, east, north = (float(matched.group(index)) for index in range(1, 5))
        if east > west and north > south:
            bounds = (west, south, east, north)
    routes = f'"{_ROUTE_CACHE_KEY}": true' in tail or f'"{_ROUTE_CACHE_KEY}":true' in tail
    return bounds, routes


def _index_entry_for(path: Path, index: dict[str, Any]) -> dict[str, Any] | None:
    """取出一份缓存的范围。索引过期时再读文件，并写回索引。"""
    try:
        stat = path.stat()
    except OSError:
        return None
    current = index.get(path.name)
    if (
        isinstance(current, dict)
        and current.get("mtime") == stat.st_mtime
        and current.get("size") == stat.st_size
        and isinstance(current.get("bounds"), list)
        and len(current["bounds"]) == 4
    ):
        return current
    bounds, routes = _peek_cache_meta(path)
    empty = False
    query_bounds = bounds is not None
    if bounds is None:
        payload = _read_cache_payload(path)
        if payload is None:
            return None
        bundle = parse_overpass_payload(payload)
        bounds = _payload_bounds(payload, bundle)
        routes = bool(payload.get(_ROUTE_CACHE_KEY))
        empty = bundle.is_empty
        query_bounds = isinstance(payload.get("fx_bounds"), list)
        if bounds is None:
            return None
    entry = {
        "bounds": [float(value) for value in bounds],
        "routes": routes,
        "query": query_bounds,
        "mtime": stat.st_mtime,
        "size": stat.st_size,
        "empty": empty,
    }
    index[path.name] = entry
    return entry


def _write_cache(
    path: Path,
    payload: dict[str, Any],
    bounds: tuple[float, float, float, float] | None = None,
) -> None:
    """写磁盘缓存。失败只记日志，不影响主流程。"""
    stored = dict(payload)
    stored[_ROUTE_CACHE_KEY] = True
    if bounds is not None:
        stored["fx_bounds"] = [float(value) for value in bounds]
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(stored, ensure_ascii=False), encoding="utf-8")
        index = _load_cache_index()
        entry = _index_entry_for(path, index)
        if entry is not None:
            _save_cache_index(index)
    except OSError as exc:
        logger.warning("写入地图上下文缓存失败 {}: {}", path, exc)


def _bounds_cover(
    cached: tuple[float, float, float, float] | None,
    needed: tuple[float, float, float, float],
    *,
    slack: float = 1e-4,
) -> bool:
    """缓存范围是否已经包住这一次要查的范围。"""
    if cached is None:
        return False
    return (
        cached[0] <= needed[0] + slack
        and cached[1] <= needed[1] + slack
        and cached[2] >= needed[2] - slack
        and cached[3] >= needed[3] - slack
    )


def _payload_bounds(payload: dict[str, Any], bundle: ContextBundle) -> tuple[float, float, float, float] | None:
    """优先用写入时记下的查询范围；旧缓存没有这项时，退回要素外包。"""
    raw = payload.get("fx_bounds")
    if isinstance(raw, list) and len(raw) == 4:
        try:
            west, south, east, north = (float(value) for value in raw)
        except (TypeError, ValueError):
            west = south = east = north = 0.0
        else:
            if east > west and north > south:
                return west, south, east, north
    return bundle.bounds


def _cache_includes_routes(path: Path) -> bool:
    """这份缓存是不是已经带上线路关系。旧缓存没有，国道会在没写编号的路上断开。"""
    if not path.is_file():
        return False
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return False
    return isinstance(payload, dict) and bool(payload.get(_ROUTE_CACHE_KEY))


def _read_covering_cache(
    bounds: tuple[float, float, float, float],
    *,
    require_routes: bool = False,
    should_stop=None,
) -> ContextBundle | None:
    """
    精确包围盒没命中时，找一份已经盖住这块范围的旧缓存。

    关闭再打开出图页时，视口外包往往会差几十米。只认完全相同的哈希，
    就会把上次整图缓存当成没有，周边道路随之消失。
    """
    needed = _expand_bbox(bounds)
    cache_dir = _cache_path(bounds).parent
    if not cache_dir.is_dir():
        return None
    index = _load_cache_index()
    before = json.dumps(index, sort_keys=True)
    best_path: Path | None = None
    best_area = -1.0
    for path in cache_dir.glob("*.json"):
        if should_stop is not None and should_stop():
            return None
        if path.name == _CACHE_INDEX_NAME or path.name.startswith("tdt-"):
            continue
        entry = _index_entry_for(path, index)
        if entry is None or entry.get("empty"):
            continue
        if require_routes and not entry.get("routes"):
            continue
        raw_bounds = entry.get("bounds")
        if not isinstance(raw_bounds, list) or len(raw_bounds) != 4:
            continue
        cached_bounds = tuple(float(value) for value in raw_bounds)
        # 旧缓存没记下查询盒，只能用要素外包。视口比外包大几百米时仍应沿用。
        slack = 1e-4 if entry.get("query") else 0.01
        if not _bounds_cover(cached_bounds, needed, slack=slack):
            continue
        area = max(0.0, cached_bounds[2] - cached_bounds[0]) * max(0.0, cached_bounds[3] - cached_bounds[1])
        # 选刚好盖住当前范围的最小缓存，避免把整座城市的旧结果整包拿来。
        if best_path is None or area < best_area:
            best_path = path
            best_area = area
    if json.dumps(index, sort_keys=True) != before:
        _save_cache_index(index)
    best: ContextBundle | None = None
    if best_path is not None:
        best = _read_cache(best_path)
        if best is not None:
            best = _clip_bundle_to_bounds(best, needed)
        logger.debug("地图上下文命中覆盖缓存: 要素 {} 个", len(best.features))
        # 裁完一个要素都不剩，说明这份旧缓存盖住的是查询盒，里面的路却不在当前范围。
        # 这时不能当成命中，否则周边道路会整层消失，也不会再去查本地或联网。
        if best.is_empty:
            return None
    return best


def _clip_bundle_to_bounds(
    bundle: ContextBundle,
    bounds: tuple[float, float, float, float],
) -> ContextBundle:
    """只保留与当前查询范围相交的要素。横穿工地的长线仍留下。"""
    from fx.features.map.infrastructure.map_context.offline import _feature_intersects

    kept = tuple(feature for feature in bundle.features if _feature_intersects(feature, bounds))
    return ContextBundle(features=kept, bounds=bounds, attribution=bundle.attribution)


def fetch_context(
    bounds: tuple[float, float, float, float],
    *,
    endpoints: Iterable[str] = DEFAULT_ENDPOINTS,
    use_cache: bool = True,
    should_stop=None,
    offline_data: Path | None = None,
    allow_network: bool = True,
    on_progress: Callable[[str], None] | None = None,
    road_source: str = "osm",
) -> ContextBundle:
    """
    获取一块区域的上下文要素。

    ``road_source`` 为 ``tianditu`` 时，高速、国道、省道改用天地图公路；
    河流、村庄和其它道路仍走下面的 OSM 路径。
    """
    bundle = _fetch_osm_context(
        bounds,
        endpoints=endpoints,
        use_cache=use_cache,
        should_stop=should_stop,
        offline_data=offline_data,
        allow_network=allow_network,
        on_progress=on_progress,
    )
    if str(road_source).strip().lower() != "tianditu":
        return bundle
    from fx.features.map.infrastructure.map_context.tianditu import (
        TIANDITU_ROAD_ATTRIBUTION,
        fetch_tianditu_major_roads,
        replace_major_roads,
    )

    roads = fetch_tianditu_major_roads(
        bounds,
        should_stop=should_stop,
        on_progress=on_progress,
        use_cache=use_cache,
        allow_network=allow_network,
    )
    if roads is None:
        note = bundle.attribution.strip()
        extra = "天地图道路这次没有取到，高速、国道、省道仍用原来的周边数据。"
        if extra not in note:
            note = f"{note}；{extra}" if note else extra
        return ContextBundle(features=bundle.features, bounds=bundle.bounds, attribution=note)
    if on_progress is not None:
        on_progress(f"天地图道路已取到 {len(roads)} 条。")
    return replace_major_roads(bundle, roads, attribution_note=TIANDITU_ROAD_ATTRIBUTION)


def _fetch_osm_context(
    bounds: tuple[float, float, float, float],
    *,
    endpoints: Iterable[str] = DEFAULT_ENDPOINTS,
    use_cache: bool = True,
    should_stop=None,
    offline_data: Path | None = None,
    allow_network: bool = True,
    on_progress: Callable[[str], None] | None = None,
) -> ContextBundle:
    """
    获取一块区域的 OSM 上下文要素。

    ## 取数顺序

    1. **磁盘缓存**：同一区域导过就有，最快，不联网。
    2. **本地离线数据**：给了 ``offline_data`` 就从文件里筛。
    3. **Overpass 在线查询**：``allow_network`` 为真时才走。
    4. 都没有 → 返回空 bundle 并说明原因。

    这个顺序刻意让**离线优先于在线**：工地现场没有网络，而本地数据是可靠的；
    在线端点又经常被限流。联网只作为"没有本地数据时的兜底"。

    ## 三种空结果要区分

    * **网络全失败** → ``attribution`` 说明取数失败，**不写缓存**
      （否则一次网络故障会被记成"这块地方没数据"，以后永远不再查）。
    * **所有端点都说空** → 写缓存。这可能是该区域真的没有要素。
    * **本地没有数据** → ``attribution`` 说明缺什么、该怎么做。

    参数:
        bounds: ``(最小经度, 最小纬度, 最大经度, 最大纬度)``，单位为度。
            退化成一个点时会自动撑开到约 200 米见方。
        endpoints: Overpass 端点。按顺序尝试。
        use_cache: 是否读写磁盘缓存。调试查询语句时置 ``False``。
        should_stop: 可选的中断回调。返回真时尽快放弃。
        offline_data: 本地 OSM 数据文件（``.geojson`` / ``.json`` / ``.osm``）。
            ``None`` 表示不用本地数据。
        allow_network: 是否允许联网。``False`` 时完全离线，
            没有本地数据就返回空（不尝试 Overpass）。
        on_progress: 可选进度回调。缓存命中、本地读取和在线查询都会报一步。

    返回:
        :class:`ContextBundle`。``is_empty`` 为真时，看 ``attribution``
        区分是"取数失败"、"缺本地数据"还是"确实没有"。
    """
    if should_stop is not None and should_stop():
        return ContextBundle.empty(OSM_ATTRIBUTION)

    def report(message: str) -> None:
        if on_progress is not None:
            on_progress(message)

    cache_path = _cache_path(bounds)
    stale_cache: ContextBundle | None = None
    if use_cache:
        cached = _read_cache(cache_path)
        # 联网时丢掉还没查线路关系的旧缓存，否则 G347 仍会停在没写编号的那段前面。
        if cached is not None and (not allow_network or _cache_includes_routes(cache_path)):
            logger.debug("地图上下文命中缓存: {} 要素 {} 个", cache_path.name, len(cached.features))
            report(f"周边要素已用本地缓存，共 {len(cached.features)} 个。")
            return cached
        if cached is not None:
            stale_cache = cached
        covering = _read_covering_cache(bounds, require_routes=allow_network, should_stop=should_stop)
        if covering is not None:
            report(f"周边要素已用本地缓存，共 {len(covering.features)} 个。")
            return covering
        if stale_cache is None and allow_network:
            stale_cache = _read_covering_cache(bounds, require_routes=False, should_stop=should_stop)

    # 本地离线数据优先于在线查询。工地没网，本地数据才是可靠来源。
    if offline_data is not None:
        report("正在从本地数据读取周边河流、道路和村庄…")
        local = _load_offline(offline_data, bounds)
        if local is not None:
            report(f"已从本地数据读到周边要素 {len(local.features)} 个。")
            return local

    if not allow_network:
        logger.info("已禁用联网，且没有可用的本地周边数据，跳过周边要素。")
        report("未联网，也没有本地周边数据，跳过河流、道路和村庄。")
        return ContextBundle.empty(_OFFLINE_NO_DATA_NOTE)

    # 村庄地名和河流道路分开查。整包查询经常因为线路太长超时，
    # 超时后地名也一起没了。分开以后，至少能把已经返回的那一半留下。
    place_query = _build_group_query(bounds, (ContextCategory.TOWN, ContextCategory.VILLAGE))
    line_categories = tuple(
        category for category in ContextCategory if category not in {ContextCategory.TOWN, ContextCategory.VILLAGE}
    )
    line_query = _build_group_query(bounds, line_categories)
    report("正在联网获取村庄地名…")
    place_payload = _request_overpass(
        place_query, endpoints=endpoints, budget_s=12.0, should_stop=should_stop
    )
    if should_stop is not None and should_stop():
        return ContextBundle.empty(OSM_ATTRIBUTION)
    report("正在联网获取河流和道路…")
    line_payload = _request_overpass(
        line_query, endpoints=endpoints, budget_s=18.0, should_stop=should_stop
    )
    if place_payload is None and line_payload is None:
        if stale_cache is not None:
            report("线路关系这次没有取到，先用上次的周边要素。")
            return stale_cache
        report(_NETWORK_FAILED_NOTE)
        return ContextBundle.empty(_NETWORK_FAILED_NOTE)

    elements: list[object] = []
    if place_payload is not None:
        elements.extend(place_payload.get("elements") or [])
    if line_payload is not None:
        elements.extend(line_payload.get("elements") or [])
    merged = {"elements": elements}
    bundle = parse_overpass_payload(merged)
    if place_payload is None or line_payload is None:
        missing = "村庄地名" if place_payload is None else "河流或道路"
        bundle = ContextBundle(
            features=bundle.features,
            bounds=bundle.bounds,
            attribution=f"{missing}这次没有取全（在线服务超时或过载），已保留取到的部分。",
        )
        logger.info(
            "地图上下文不完整: {} 个要素（{} 类），缺 {}",
            len(bundle.features),
            len(bundle.present_categories()),
            missing,
        )
        report(bundle.attribution)
        return bundle

    if use_cache:
        _write_cache(cache_path, merged, _expand_bbox(bounds))
    logger.info("地图上下文: 解析出 {} 个要素（{} 类）", len(bundle.features), len(bundle.present_categories()))
    report(f"已取到周边要素 {len(bundle.features)} 个。")
    return bundle
