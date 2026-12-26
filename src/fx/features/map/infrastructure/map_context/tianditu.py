"""从天地图数据 API 读取公路矢量，供出图叠高速、国道、省道。

天地图公开的是 1:100 万 WFS 图层 ``LRDL``。它比 OpenStreetMap 稀，但和天地图
底图同一套数据，线路编号也直接写在 ``RN`` 上。县道、乡道仍留给原来的周边来源。

密钥与瓦片共用 :func:`~fx.features.map.drawing.tile_sources.tianditu_token`，
不写进源码，也不进日志。
"""

from __future__ import annotations

import json
import urllib.error
import urllib.parse
import urllib.request
from collections.abc import Callable, Iterable
from pathlib import Path
from typing import Any

from loguru import logger

from fx.paths import get_app_data_dir
from fx.features.map.drawing.tile_sources import tianditu_token
from fx.features.map.infrastructure.map_context.model import (
    ContextBundle,
    ContextCategory,
    ContextFeature,
)
from fx.features.map.infrastructure.ovital.model import GeometryKind, MapPart

__all__ = [
    "TIANDITU_ROAD_ATTRIBUTION",
    "classify_tianditu_road",
    "features_from_tianditu_geojson",
    "fetch_tianditu_major_roads",
    "replace_major_roads",
]

TIANDITU_ROAD_ATTRIBUTION = "高速、国道、省道来自天地图（© 国家基础地理信息中心）"

_WFS_URL = "https://gisserver.tianditu.gov.cn/TDTService/wfs"
_MAJOR_ROADS = frozenset(
    {ContextCategory.HIGHWAY, ContextCategory.NATIONAL, ContextCategory.PROVINCIAL}
)
_PAGE_SIZE = 2000
_REQUEST_TIMEOUT_S = 30.0


def classify_tianditu_road(properties: dict[str, Any]) -> ContextCategory | None:
    """
    把天地图公路属性收成出图类别。

    技术等级 ``高`` 或名称里带「高速」的，收成高速公路。其余按编号：
    ``G`` 开头是国道，``S`` 开头是省道。县道、乡道返回 ``None``，不替换 OSM。
    """
    grade = str(properties.get("RTEG") or "").strip()
    name = str(properties.get("NAME") or "").strip()
    ref = str(properties.get("RN") or "").strip().upper()
    code = str(properties.get("GB") or "").strip()
    if grade == "高" or "高速" in name:
        return ContextCategory.HIGHWAY
    if ref.startswith("G") or code == "420101":
        return ContextCategory.NATIONAL
    if ref.startswith("S") or code == "420201":
        return ContextCategory.PROVINCIAL
    return None


def _road_display_name(category: ContextCategory, properties: dict[str, Any]) -> str:
    """国道、省道优先写编号；高速公路有编号时也写编号。"""
    ref = str(properties.get("RN") or "").strip().upper()
    name = str(properties.get("NAME") or "").strip()
    if category in {ContextCategory.NATIONAL, ContextCategory.PROVINCIAL, ContextCategory.HIGHWAY} and ref:
        return ref
    return name or ref


def _parts_from_geometry(geometry: dict[str, Any] | None) -> tuple[MapPart, ...]:
    """GeoJSON 线 → 地图折线。多段线拆成多段。"""
    if not isinstance(geometry, dict):
        return ()
    kind = str(geometry.get("type") or "")
    coords = geometry.get("coordinates")
    lines: list[list[Any]] = []
    if kind == "LineString" and isinstance(coords, list):
        lines.append(coords)
    elif kind == "MultiLineString" and isinstance(coords, list):
        lines.extend(part for part in coords if isinstance(part, list))
    parts: list[MapPart] = []
    for line in lines:
        vertices: list[tuple[float, float]] = []
        for point in line:
            if not isinstance(point, (list, tuple)) or len(point) < 2:
                continue
            try:
                lon = float(point[0])
                lat = float(point[1])
            except (TypeError, ValueError):
                continue
            vertices.append((lon, lat))
        if len(vertices) >= 2:
            parts.append(MapPart(GeometryKind.LINE, tuple(vertices)))
    return tuple(parts)


def features_from_tianditu_geojson(payload: dict[str, Any]) -> tuple[ContextFeature, ...]:
    """把 WFS GeoJSON 收成高速、国道、省道。其它道路丢掉。"""
    features: list[ContextFeature] = []
    for index, item in enumerate(payload.get("features") or []):
        if not isinstance(item, dict):
            continue
        properties = item.get("properties") if isinstance(item.get("properties"), dict) else {}
        category = classify_tianditu_road(properties)
        if category is None:
            continue
        parts = _parts_from_geometry(item.get("geometry") if isinstance(item.get("geometry"), dict) else None)
        if not parts:
            continue
        object_id = properties.get("OBJECTID") or item.get("id") or index
        features.append(
            ContextFeature(
                id=f"tdt/{object_id}",
                category=category,
                parts=parts,
                name=_road_display_name(category, properties),
            )
        )
    return tuple(features)


def replace_major_roads(
    bundle: ContextBundle,
    roads: Iterable[ContextFeature],
    *,
    attribution_note: str = TIANDITU_ROAD_ATTRIBUTION,
) -> ContextBundle:
    """用天地图的高速、国道、省道替换原来的同类线，河流村庄保持不动。"""
    kept = tuple(feature for feature in bundle.features if feature.category not in _MAJOR_ROADS)
    merged = kept + tuple(roads)
    note = bundle.attribution.strip()
    if attribution_note and attribution_note not in note:
        note = f"{note}；{attribution_note}" if note else attribution_note
    return ContextBundle(features=merged, bounds=bundle.bounds, attribution=note)


def fetch_tianditu_major_roads(
    bounds: tuple[float, float, float, float],
    *,
    should_stop: Callable[[], bool] | None = None,
    on_progress: Callable[[str], None] | None = None,
    use_cache: bool = True,
    allow_network: bool = True,
) -> tuple[ContextFeature, ...] | None:
    """
    按经纬度范围取天地图高速、国道、省道。

    没有密钥、请求失败时返回 ``None``，调用方继续用原来的道路。
    """
    token = tianditu_token()
    cache_path = _cache_path(bounds)
    if use_cache:
        cached = _read_cache(cache_path)
        if cached is not None:
            return cached
    if not allow_network:
        return None
    if not token:
        logger.info("未配置 TIANDITU_TK，跳过天地图道路查询。")
        return None
    if on_progress is not None:
        on_progress("正在从天地图读取高速、国道和省道…")
    payload = _download_wfs(bounds, token, should_stop=should_stop)
    if payload is None:
        return None
    features = features_from_tianditu_geojson(payload)
    if use_cache:
        _write_cache(cache_path, payload)
    return features


def _download_wfs(
    bounds: tuple[float, float, float, float],
    token: str,
    *,
    should_stop: Callable[[], bool] | None,
) -> dict[str, Any] | None:
    """分页拉取 LRDL。单页失败则整次放弃，避免只画半截路网。"""
    west, south, east, north = bounds
    collected: list[Any] = []
    start = 0
    matched = None
    while True:
        if should_stop is not None and should_stop():
            return None
        params = {
            "service": "WFS",
            "version": "1.1.0",
            "request": "GetFeature",
            "typeName": "LRDL",
            "outputFormat": "application/json",
            "srsName": "EPSG:4326",
            "bbox": f"{west},{south},{east},{north},EPSG:4326",
            "maxFeatures": str(_PAGE_SIZE),
            "startIndex": str(start),
            "tk": token,
        }
        url = f"{_WFS_URL}?{urllib.parse.urlencode(params)}"
        try:
            request = urllib.request.Request(url, headers={"User-Agent": "fx-map-context/1.0"})
            with urllib.request.urlopen(request, timeout=_REQUEST_TIMEOUT_S) as response:
                raw = response.read()
            payload = json.loads(raw.decode("utf-8"))
        except (urllib.error.URLError, TimeoutError, json.JSONDecodeError, OSError) as exc:
            logger.warning("天地图道路查询失败: {}", type(exc).__name__)
            return None
        if not isinstance(payload, dict):
            return None
        page = payload.get("features") or []
        if not isinstance(page, list):
            return None
        collected.extend(page)
        matched = payload.get("numberMatched", payload.get("totalFeatures"))
        start += len(page)
        if not page or (isinstance(matched, int) and start >= matched) or len(page) < _PAGE_SIZE:
            break
    return {"type": "FeatureCollection", "features": collected}


def _cache_path(bounds: tuple[float, float, float, float]) -> Path:
    """天地图道路单独缓存，避免和 Overpass 结果混在同一个文件里。"""
    import hashlib

    west, south, east, north = bounds
    key = f"tdt-lrdl:{west:.6f},{south:.6f},{east:.6f},{north:.6f}"
    digest = hashlib.sha1(key.encode("utf-8")).hexdigest()[:16]
    return get_app_data_dir() / "map-context" / f"tdt-{digest}.json"


def _read_cache(path: Path) -> tuple[ContextFeature, ...] | None:
    if not path.is_file():
        return None
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    if not isinstance(payload, dict):
        return None
    return features_from_tianditu_geojson(payload)


def _write_cache(path: Path, payload: dict[str, Any]) -> None:
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")
    except OSError as exc:
        logger.warning("写入天地图道路缓存失败 {}: {}", path, exc)
