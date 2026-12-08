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
from collections.abc import Iterable
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from loguru import logger

from fx.paths import get_app_data_dir
from fx.services.map_context.model import (
    ContextBundle,
    ContextCategory,
    ContextFeature,
)
from fx.services.ovital.model import GeometryKind, MapPart

__all__ = [
    "OSM_ATTRIBUTION",
    "OverpassError",
    "build_overpass_query",
    "fetch_context",
    "parse_overpass_payload",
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
    from fx.services.map_context.offline import load_offline_context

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
    "https://overpass-api.de/api/interpreter",
    "https://overpass.private.coffee/api/interpreter",
    "https://overpass.kumi.systems/api/interpreter",
    "https://overpass.osm.ch/api/interpreter",
)

#: 单个请求的超时。走廊级别的范围实测十几秒，20 秒够用。
#: 原先设 120 秒，端点挂掉时用户要干等两分钟——这个代价比"偶尔超时重试"高得多。
_REQUEST_TIMEOUT_S = 20.0

#: 一次取数的**总**时间预算（秒）。超了就停止尝试剩余端点。
#:
#: 没有这个上限时，4 个端点各等 30 秒 = 2 分钟，导出过程看起来像卡死。
#: 实测：主端点 502 立刻失败，但两个超时端点会各耗满 20 秒。
_BUDGET_S = 45.0

#: 连续失败这么多次的端点，本次会话内排到最后再试。
#: 公共 Overpass 端点被限流是常态，但让它每次都排在第一个去撞墙毫无意义。
_DEMOTE_AFTER_FAILURES = 1

#: 本会话内各端点的失败计数。键是端点 URL，值是连续失败次数。
_endpoint_failures: dict[str, int] = {}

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
        'way["highway"~"^(primary|primary_link|secondary|secondary_link|tertiary|tertiary_link)$"]',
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
        'node["place"~"^(town|city|suburb|county)$"]',
    ),
    (
        ContextCategory.VILLAGE,
        'node["place"~"^(village|hamlet|isolated_dwellings)$"]',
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
    return "\n".join(lines)


def _selections() -> tuple[_Selection, ...]:
    """把类别过滤表展开成选择语句列表。"""
    return tuple(_Selection(category, statement) for category, statement in _CATEGORY_FILTERS)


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
        if place in {"town", "city", "suburb", "county"}:
            return ContextCategory.TOWN
        if place in {"village", "hamlet", "isolated_dwellings"}:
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
    if highway in {"motorway", "motorway_link", "trunk", "trunk_link"}:
        return ContextCategory.HIGHWAY
    if highway in {
        "primary",
        "primary_link",
        "secondary",
        "secondary_link",
        "tertiary",
        "tertiary_link",
    }:
        return ContextCategory.ARTERIAL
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
    features: dict[str, ContextFeature] = {}
    min_lon = min_lat = max_lon = max_lat = None

    for element in elements:
        category = _category_of(element)
        if category is None:
            continue
        geometry = _element_geometry(element)
        if geometry is None:
            continue
        element_type = element.get("type", "way")
        element_id = element.get("id")
        feature_id = f"{element_type}/{element_id}"
        tags = element.get("tags") or {}
        name = tags.get("name:zh") or tags.get("name") or tags.get("ref") or ""
        existing = features.get(feature_id)
        if existing is None:
            features[feature_id] = ContextFeature(
                id=feature_id,
                category=category,
                parts=(geometry,),
                name=str(name),
            )
        else:
            merged = ContextFeature(
                id=existing.id,
                category=existing.category,
                parts=_merge_parts((*existing.parts, geometry)),
                name=existing.name or str(name),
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
    return ContextBundle(features=ordered, bounds=bounds, attribution=OSM_ATTRIBUTION)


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
    # 降级组里失败次数少的排前面
    degraded.sort(key=lambda url: _endpoint_failures.get(url, 0))
    return healthy + degraded


def reset_endpoint_health() -> None:
    """
    清空端点健康记录。

    测试用。生产流程里不需要调——失败的端点会随着成功一次自动恢复。
    """
    _endpoint_failures.clear()


def _request_overpass(
    query: str,
    *,
    endpoints: Iterable[str],
    require_data: bool = True,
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

    body = urllib.parse.urlencode({"data": query}).encode("utf-8")
    headers = {"User-Agent": "fx-map-context/1.0"}
    failures: list[str] = []
    empty_endpoints: list[str] = []
    deadline = time.monotonic() + _BUDGET_S

    for endpoint in _ordered_endpoints(endpoints):
        remaining = deadline - time.monotonic()
        if remaining <= 1.0:
            failures.append(f"{endpoint} (放弃：总耗时已超过 {_BUDGET_S:.0f}s 预算)")
            break
        try:
            request = urllib.request.Request(endpoint, data=body, headers=headers)
            with urllib.request.urlopen(request, timeout=min(_REQUEST_TIMEOUT_S, remaining)) as response:
                raw = response.read()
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


def _read_cache(path: Path) -> ContextBundle | None:
    """读磁盘缓存。文件损坏时当作没命中。"""
    if not path.is_file():
        return None
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    return parse_overpass_payload(payload)


def _write_cache(path: Path, payload: dict[str, Any]) -> None:
    """写磁盘缓存。失败只记日志，不影响主流程。"""
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")
    except OSError as exc:
        logger.warning("写入地图上下文缓存失败 {}: {}", path, exc)


def fetch_context(
    bounds: tuple[float, float, float, float],
    *,
    endpoints: Iterable[str] = DEFAULT_ENDPOINTS,
    use_cache: bool = True,
    should_stop=None,
    offline_data: Path | None = None,
    allow_network: bool = True,
) -> ContextBundle:
    """
    获取一块区域的上下文要素。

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

    返回:
        :class:`ContextBundle`。``is_empty`` 为真时，看 ``attribution``
        区分是"取数失败"、"缺本地数据"还是"确实没有"。
    """
    if should_stop is not None and should_stop():
        return ContextBundle.empty(OSM_ATTRIBUTION)

    cache_path = _cache_path(bounds)
    if use_cache:
        cached = _read_cache(cache_path)
        if cached is not None:
            logger.debug("地图上下文命中缓存: {} 要素 {} 个", cache_path.name, len(cached.features))
            return cached

    # 本地离线数据优先于在线查询。工地没网，本地数据才是可靠来源。
    if offline_data is not None:
        local = _load_offline(offline_data, bounds)
        if local is not None:
            return local

    if not allow_network:
        logger.info("已禁用联网，且没有可用的本地周边数据，跳过周边要素。")
        return ContextBundle.empty(_OFFLINE_NO_DATA_NOTE)

    query = build_overpass_query(bounds)
    payload = _request_overpass(query, endpoints=endpoints)
    if payload is None:
        # 网络全失败。不写缓存，下次还要重试。
        return ContextBundle.empty(_NETWORK_FAILED_NOTE)

    if should_stop is not None and should_stop():
        return ContextBundle.empty(OSM_ATTRIBUTION)

    bundle = parse_overpass_payload(payload)
    if use_cache:
        # 空结果也缓存：所有端点都查过了才走到这里，说明这块区域大概率真的没有。
        _write_cache(cache_path, payload)
    logger.info("地图上下文: 解析出 {} 个要素（{} 类）", len(bundle.features), len(bundle.present_categories()))
    return bundle
