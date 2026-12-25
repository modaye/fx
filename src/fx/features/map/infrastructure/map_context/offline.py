"""从本地文件读取周边要素，完全离线。

这是 Overpass 的替代品。公共 Overpass 端点被限流时（实测四个端点全挂），
只要本地有一份 OSM 数据，导出图照样能画出河流与道路。

## 支持两种格式

* **GeoJSON**（``.geojson`` / ``.json``）：``osmium export`` 或任何工具导出的
  标准 GeoJSON。结构简单、解析可靠，**推荐**。
* **OSM JSON**（``.osm``）：Overpass 风格或 JOSM 保存的 ``{"elements": [...]}``。
  与在线模式的响应格式一致，因此能直接复用解析逻辑。

**不支持 ``.osm.pbf``**：那是二进制 protobuf 格式，需要 ``osmium``/``pyosmium``
或自己实现 PBF 解码。刻意不做——引入一个 C++ 工具链给部署添麻烦，
而且用户完全可以用 ``osmium export`` 转成 GeoJSON（一条命令）。

## 数据从哪来

实测（2026-11，国内网络）：

* ``download.geofabrik.de`` —— **连不上**（``URLError``）
* ``download.bbbike.org`` —— 可连，但只有 Beijing 一个中国城市
* 自建 ``osmium`` + 任何能拿到的 ``.osm.pbf`` —— 最可靠

因此本模块**只管读本地文件**，不负责下载。下载由用户自行解决，
程序不去猜哪个镜像可用。
"""

from __future__ import annotations

import itertools
import json
from pathlib import Path
from typing import Any

from loguru import logger

from fx.features.map.infrastructure.map_context.model import (
    ContextBundle,
    ContextCategory,
    ContextFeature,
)
from fx.features.map.infrastructure.map_context.overpass import (
    _category_of,
    _element_geometry,
    _tag_is_tunnel,
)
from fx.features.map.infrastructure.ovital.model import GeometryKind, MapPart

__all__ = [
    "LOCAL_ATTRIBUTION",
    "SUPPORTED_SUFFIXES",
    "build_index",
    "load_offline_context",
    "read_local_file",
]

LOCAL_ATTRIBUTION = "周边要素来自本地 OSM 数据（© OpenStreetMap 贡献者，ODbL）"

#: 能读的文件后缀。``.pbf`` 刻意不在内——二进制格式需要额外工具链。
SUPPORTED_SUFFIXES = frozenset({".geojson", ".json", ".osm"})

#: GeoJSON 里认这些属性作为"要素类别"。
#: 用 osmium 导出的 GeoJSON 会把 OSM tag 平铺在 properties 里，
#: 例如 ``{"highway": "primary", "name": "G212"}``。
_GEOJSON_KIND_KEYS = ("waterway", "highway", "railway", "place")

#: 按面积粗估的 GeoJSON 索引内存占用系数。
#: 100 万个要素大约占 300 MB，因此超过这个数要提醒用户。
_LARGE_FEATURE_COUNT = 500_000


# ---------------------------------------------------------------- 类别判定


def _category_from_properties(properties: dict[str, Any], *, geometry_type: str = "") -> ContextCategory | None:
    """
    从 GeoJSON 的 ``properties`` 判断要素类别。

    复刻 :func:`fx.features.map.infrastructure.map_context.overpass._category_of` 的规则，
    只是数据来源不同：那边读 ``element["tags"]`` 且自己知道是 node 还是 way，
    这边要额外把 GeoJSON 的 ``geometry.type`` 折算成 OSM 的 node/way。

    这一步必须做对：``place=village`` 只在 **node** 上才算村庄，
    当成 way 传进去就会被判为「认不出」，村庄整层丢失。

    参数:
        properties: GeoJSON feature 的 ``properties``。
        geometry_type: GeoJSON 的 ``geometry.type``，如 ``Point`` / ``LineString``。

    返回:
        类别。认不出时返回 ``None``（该要素被忽略）。
    """
    if not any(key in properties for key in _GEOJSON_KIND_KEYS):
        return None
    # GeoJSON 的 Point 对应 OSM node，其余对应 way。
    osm_type = "node" if geometry_type == "Point" else "way"
    # 复用在线模式的判定：把 properties 当成 tags 传给同一个函数。
    # 这样两边的分类规则只有一处定义，不会出现"同一份数据两种来源不同结果"。
    return _category_of({"type": osm_type, "tags": properties})


def _feature_name(properties: dict[str, Any]) -> str:
    """取要素名称：优先中文名，其次通用名，最后道路编号。"""
    for key in ("name:zh", "name", "ref"):
        value = properties.get(key)
        if isinstance(value, str) and value.strip():
            return value.strip()
    return ""


# ---------------------------------------------------------------- 坐标解析


def _geometry_parts(geometry: dict[str, Any]) -> tuple[MapPart, ...]:
    """
    把 GeoJSON geometry 转成 ``MapPart`` 序列。

    支持 ``Point`` / ``LineString`` / ``MultiLineString`` / ``Polygon`` /
    ``MultiPolygon``。多边形取外环——内环（湖心岛）在导出图上画不出来，
    忽略也不会误导读者。

    参数:
        geometry: GeoJSON geometry 对象。

    返回:
        几何段。无法识别或顶点不足时返回空元组。
    """
    kind = geometry.get("type")
    coordinates = geometry.get("coordinates")

    if kind == "Point":
        if not coordinates or len(coordinates) < 2:
            return ()
        return (MapPart(GeometryKind.POINT, ((float(coordinates[0]), float(coordinates[1])),)),)

    if kind == "LineString":
        part = _line_part(coordinates)
        return () if part is None else (part,)

    if kind == "MultiLineString":
        parts = []
        for line in coordinates or ():
            part = _line_part(line)
            if part is not None:
                parts.append(part)
        return tuple(parts)

    if kind == "Polygon":
        # 只取外环。coordinates[0] 是外环，其余是内环。
        if not coordinates:
            return ()
        part = _line_part(coordinates[0], prefer_ring=True)
        return () if part is None else (part,)

    if kind == "MultiPolygon":
        parts = []
        for polygon in coordinates or ():
            if polygon:
                part = _line_part(polygon[0], prefer_ring=True)
                if part is not None:
                    parts.append(part)
        return tuple(parts)

    return ()


def _line_part(raw: Any, *, prefer_ring: bool = False) -> MapPart | None:
    """
    坐标数组 → 折线或闭合环。

    参数:
        raw: ``[[lon, lat], ...]`` 形式。
        prefer_ring: 是否要求闭合（多边形为真）。

    返回:
        几何段。顶点不足两个时返回 ``None``。
    """
    if not raw:
        return None
    vertices: list[tuple[float, float]] = []
    for point in raw:
        if not isinstance(point, (list, tuple)) or len(point) < 2:
            continue
        try:
            lon = float(point[0])
            lat = float(point[1])
        except (TypeError, ValueError):
            continue
        # 超出经纬度范围的坐标是坏数据，丢掉。
        if not (-180.0 <= lon <= 180.0 and -90.0 <= lat <= 90.0):
            continue
        vertices.append((lon, lat))
    if len(vertices) < 2:
        return None
    closed = len(vertices) >= 4 and vertices[0] == vertices[-1]
    if prefer_ring and len(vertices) >= 3 and not closed:
        vertices.append(vertices[0])
        closed = True
    kind = GeometryKind.RING if closed else GeometryKind.LINE
    return MapPart(kind, tuple(vertices))


# ---------------------------------------------------------------- 文件读取


def read_local_file(path: Path) -> list[ContextFeature]:
    """
    读一份本地 OSM 数据文件，转成上下文要素。

    自动识别 GeoJSON 与 OSM JSON。认不出的要素跳过，不报错——
    用户拿到的可能是全量 OSM 数据，里面绝大多数 tag 与地图无关。

    参数:
        path: 文件路径。

    返回:
        要素列表。文件读不出来时返回空列表（记日志）。

    异常:
        ValueError: 后缀不支持。
    """
    suffix = path.suffix.lower()
    if suffix not in SUPPORTED_SUFFIXES:
        raise ValueError(
            f"不支持的离线数据格式 {suffix}。"
            f"可用：{'、'.join(sorted(SUPPORTED_SUFFIXES))}。"
            "若是 .osm.pbf，请先用 osmium export 转成 .geojson。"
        )

    try:
        raw = path.read_text(encoding="utf-8")
    except OSError as exc:
        logger.warning("读取离线数据失败 {}: {}", path, exc)
        return []
    try:
        payload = json.loads(raw)
    except ValueError as exc:
        logger.warning("离线数据不是合法 JSON {}: {}", path, exc)
        return []

    if not isinstance(payload, dict):
        logger.warning("离线数据顶层不是对象: {}", path)
        return []

    # GeoJSON 有 features；OSM JSON 有 elements。用这个区分格式。
    if "features" in payload:
        features = _read_geojson(payload)
    elif "elements" in payload:
        features = _read_osm_json(payload)
    else:
        logger.warning("离线数据既不是 GeoJSON 也不是 OSM JSON: {}", path)
        return []

    if len(features) >= _LARGE_FEATURE_COUNT:
        logger.info("离线数据较大（{} 个要素），首次加载会占用较多内存。", len(features))
    logger.info("离线数据 {}: 解析出 {} 个相关要素", path.name, len(features))
    return features


def _read_geojson(payload: dict[str, Any]) -> list[ContextFeature]:
    """读 GeoJSON FeatureCollection。"""
    features: list[ContextFeature] = []
    for index, item in enumerate(payload.get("features") or ()):
        if not isinstance(item, dict):
            continue
        properties = item.get("properties") or {}
        if not isinstance(properties, dict):
            continue
        geometry = item.get("geometry")
        if not isinstance(geometry, dict):
            continue
        category = _category_from_properties(properties, geometry_type=str(geometry.get("type", "")))
        if category is None:
            continue
        parts = _geometry_parts(geometry)
        if not parts:
            continue
        place = properties.get("place")
        features.append(
            ContextFeature(
                id=str(item.get("id") or f"local/{index}"),
                category=category,
                parts=parts,
                name=_feature_name(properties),
                place=place if isinstance(place, str) else "",
                tunnel=_tag_is_tunnel(properties),
            )
        )
    return features


def _read_osm_json(payload: dict[str, Any]) -> list[ContextFeature]:
    """
    读 OSM JSON（Overpass 风格）。

    直接复用在线模式的 ``_category_of`` 与 ``_element_geometry``，
    保证同一份数据两种来源解析结果一致。
    """
    features: dict[str, ContextFeature] = {}
    for element in payload.get("elements") or ():
        if not isinstance(element, dict):
            continue
        category = _category_of(element)
        if category is None:
            continue
        geometry = _element_geometry(element)
        if geometry is None:
            continue
        element_type = element.get("type", "way")
        feature_id = f"local/{element_type}/{element.get('id')}"
        tags = element.get("tags") or {}
        name = tags.get("name:zh") or tags.get("name") or tags.get("ref") or ""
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
            features[feature_id] = ContextFeature(
                id=existing.id,
                category=existing.category,
                parts=(*existing.parts, geometry),
                name=existing.name or str(name),
                place=existing.place or place,
                tunnel=existing.tunnel or tunnel,
            )
    return list(features.values())


# ---------------------------------------------------------------- 空间筛选


def build_index(features: list[ContextFeature]) -> dict[str, Any]:
    """
    为要素建一个按经纬度分的粗网格索引。

    不引入 ``shapely``：它是个带 C 扩展的大依赖，而这里只需要"筛掉明显不相交
    的要素"。0.01 度（约 1 公里）的网格足够，因为导出图范围通常几十公里。

    ## 为什么要把要素放进它跨越的所有格子

    只按顶点登记是不够的：一条横穿整个范围的长道路，它的两个顶点可能都在
    范围外很远，只在中间穿过——按顶点登记的话候选集里根本没有它，会被整条丢掉。
    因此对每一段折线，沿它经过的格子逐个登记。

    参数:
        features: 全部要素。

    返回:
        ``{"cell": 0.01, "buckets": {(gx, gy): [要素编号...]}}``。
    """
    cell = 0.01
    buckets: dict[tuple[int, int], list[int]] = {}
    for index, feature in enumerate(features):
        cells: set[tuple[int, int]] = set()
        for part in feature.parts:
            vertices = part.vertices
            for lon, lat in vertices:
                cells.add((int(lon // cell), int(lat // cell)))
            # 相邻顶点之间沿格线走一遍，把跨过的格子也登记上。
            for start, end in itertools.pairwise(vertices):
                cells.update(_cells_on_segment(start, end, cell))
        for key in cells:
            buckets.setdefault(key, []).append(index)
    return {"cell": cell, "buckets": buckets}


def _cells_on_segment(
    start: tuple[float, float],
    end: tuple[float, float],
    cell: float,
) -> set[tuple[int, int]]:
    """
    线段经过的所有格子。

    用参数采样而不是精确的网格遍历（DDA）：格子是 0.01 度（约 1 公里），
    按 1/4 格长采样足以覆盖，而且代码简单不易出错。这里是**索引**，
    多登记几个格子只会让候选集略大，不会漏；精确判断交给
    :func:`_feature_intersects` 做。

    参数:
        start: 起点 ``(经度, 纬度)``。
        end: 终点。
        cell: 格子边长（度）。

    返回:
        格子坐标集合。
    """
    dx = end[0] - start[0]
    dy = end[1] - start[1]
    # 采样步数按格子的四分之一算，保证不会有格子被跳过。
    steps = int(max(abs(dx), abs(dy)) / (cell * 0.25)) + 1
    # 上限防止极端长线（跨半球）把采样数撑爆。
    steps = min(steps, 4000)
    found: set[tuple[int, int]] = set()
    for step in range(steps + 1):
        ratio = step / steps
        lon = start[0] + dx * ratio
        lat = start[1] + dy * ratio
        found.add((int(lon // cell), int(lat // cell)))
    return found


def _candidate_indices(
    index: dict[str, Any],
    bounds: tuple[float, float, float, float],
) -> set[int]:
    """
    按范围取候选要素编号。

    格子向外多扫 **一圈**：一条横穿范围的道路，它的顶点可能全都落在范围外的相邻
    格子里，只扫范围内的格子会漏掉它。多扫一圈的代价很小（大约多查 2 倍格子），
    换来的是不漏掉横穿要素。

    参数:
        index: :func:`build_index` 的结果。
        bounds: 经纬度范围。

    返回:
        候选要素编号集合。仍需 :func:`_feature_intersects` 精确复核。
    """
    min_lon, min_lat, max_lon, max_lat = bounds
    cell = index["cell"]
    buckets: dict[tuple[int, int], list[int]] = index["buckets"]
    found: set[int] = set()
    for gx in range(int(min_lon // cell) - 1, int(max_lon // cell) + 2):
        for gy in range(int(min_lat // cell) - 1, int(max_lat // cell) + 2):
            found.update(buckets.get((gx, gy), ()))
    return found


def _feature_intersects(feature: ContextFeature, bounds: tuple[float, float, float, float]) -> bool:
    """
    要素是否与范围相交。

    不能只查"有没有顶点落在范围内"：一条**横穿**区域的道路两端都在范围外，
    但中间穿过来了，只看顶点会把它整条丢掉。实际走廊图里这种很常见
    （高速、主河道往往横穿工地）。

    判定分两步：

    1. 外接框相交吗？不相交直接排除（这一步最快，排掉绝大多数）。
    2. 有顶点在范围内 → 命中。
    3. 否则看每一段折线是否穿过范围矩形（线段与矩形求交）。

    参数:
        feature: 待判定的要素。
        bounds: ``(最小经度, 最小纬度, 最大经度, 最大纬度)``。

    返回:
        相交为 ``True``。
    """
    min_lon, min_lat, max_lon, max_lat = bounds
    for part in feature.parts:
        vertices = part.vertices
        if not vertices:
            continue
        # 第 1 步：外接框不相交就可以整段跳过。
        lons = [vertex[0] for vertex in vertices]
        lats = [vertex[1] for vertex in vertices]
        if max(lons) < min_lon or min(lons) > max_lon or max(lats) < min_lat or min(lats) > max_lat:
            continue
        # 第 2 步：有顶点在范围内。
        for lon, lat in vertices:
            if min_lon <= lon <= max_lon and min_lat <= lat <= max_lat:
                return True
        # 第 3 步：线段穿过范围（两端都在外但中间经过）。
        if len(vertices) == 1:
            continue
        for start, end in itertools.pairwise(vertices):
            if _segment_hits_box(start, end, bounds):
                return True
    return False


def _segment_hits_box(
    start: tuple[float, float],
    end: tuple[float, float],
    bounds: tuple[float, float, float, float],
) -> bool:
    """
    线段是否与矩形相交（Liang–Barsky 裁剪）。

    只用来判断"相不相交"，不需要真正的交点坐标，因此用裁剪法而不是
    求交后再判界——后者要处理平行、重合等退化情况，容易出错。

    参数:
        start: 线段起点 ``(经度, 纬度)``。
        end: 线段终点。
        bounds: ``(最小经度, 最小纬度, 最大经度, 最大纬度)``。

    返回:
        相交为 ``True``。
    """
    min_lon, min_lat, max_lon, max_lat = bounds
    x0, y0 = start
    dx = end[0] - x0
    dy = end[1] - y0

    # 裁剪参数区间 [t0, t1]。
    t0, t1 = 0.0, 1.0
    for p, q in (
        (-dx, x0 - min_lon),
        (dx, max_lon - x0),
        (-dy, y0 - min_lat),
        (dy, max_lat - y0),
    ):
        if p == 0:
            # 该方向平行于边界；q < 0 表示完全在外侧。
            if q < 0:
                return False
            continue
        ratio = q / p
        if p < 0:
            if ratio > t1:
                return False
            t0 = max(t0, ratio)
        else:
            if ratio < t0:
                return False
            t1 = min(t1, ratio)
    return t0 <= t1


def load_offline_context(
    bounds: tuple[float, float, float, float],
    *,
    data_file: Path | None = None,
    index: dict[str, Any] | None = None,
    features: list[ContextFeature] | None = None,
) -> ContextBundle:
    """
    从本地数据取一块范围的上下文要素。

    只返回**有顶点落在范围内**的要素。跨出边界的道路会被完整保留
    （不裁剪），因为导出时本来就需要画到图外一点，裁掉反而会看到断头路。

    参数:
        bounds: ``(最小经度, 最小纬度, 最大经度, 最大纬度)``。
        data_file: 数据文件路径。给了它就现读现建索引（慢，适合一次性调用）。
        index: 预先建好的索引（见 :func:`build_index`）。批量导出时复用。
        features: 与 ``index`` 对应的要素列表。

    返回:
        :class:`ContextBundle`。本地没有数据时 ``is_empty`` 为真，
        且 ``attribution`` 会说明原因。
    """
    if features is None:
        if data_file is None:
            return ContextBundle.empty(_NO_LOCAL_DATA_NOTE)
        features = read_local_file(data_file)
        if not features:
            return ContextBundle.empty(_NO_LOCAL_DATA_NOTE)
        index = build_index(features)

    assert index is not None
    candidates = _candidate_indices(index, bounds)
    selected = [
        features[position]
        for position in candidates
        if 0 <= position < len(features) and _feature_intersects(features[position], bounds)
    ]
    if not selected:
        return ContextBundle.empty(_NO_ELEMENTS_IN_AREA_NOTE)

    # 计算实际范围，供导出时对齐。
    min_lon = min_lat = max_lon = max_lat = None
    for feature in selected:
        for part in feature.parts:
            for lon, lat in part.vertices:
                if min_lon is None:
                    min_lon = max_lon = lon
                    min_lat = max_lat = lat
                else:
                    min_lon = min(min_lon, lon)
                    max_lon = max(max_lon, lon)
                    min_lat = min(min_lat, lat)
                    max_lat = max(max_lat, lat)
    computed = (
        (float(min_lon), float(min_lat), float(max_lon), float(max_lat))
        if min_lon is not None and min_lat is not None and max_lon is not None and max_lat is not None
        else None
    )
    from fx.features.map.infrastructure.map_context.overpass import refine_context_bundle

    return refine_context_bundle(
        ContextBundle(
            features=tuple(sorted(selected, key=lambda item: item.id)),
            bounds=computed,
            attribution=LOCAL_ATTRIBUTION,
        )
    )


_NO_LOCAL_DATA_NOTE = (
    "没有可用的本地周边数据。请在设置里指定一份 OSM 离线数据（.geojson），"
    "或联网时导出一次以生成缓存。"
)

_NO_ELEMENTS_IN_AREA_NOTE = "本地数据覆盖范围内没有该区域的河流、道路或村庄。"
