"""地图标注用的大地测量小工具（不引 shapely / pyproj）。"""

from __future__ import annotations

import math

__all__ = ["format_distance_m", "haversine_m", "path_length_m"]

#: WGS84 平均地球半径（米），与常见 GIS 量距一致。
_EARTH_RADIUS_M = 6_371_008.8


def haversine_m(lon1: float, lat1: float, lon2: float, lat2: float) -> float:
    """两点间大圆距离（米）。输入为 WGS84 经纬度。"""
    phi1 = math.radians(lat1)
    phi2 = math.radians(lat2)
    d_phi = phi2 - phi1
    d_lambda = math.radians(lon2 - lon1)
    a = math.sin(d_phi / 2) ** 2 + math.cos(phi1) * math.cos(phi2) * math.sin(d_lambda / 2) ** 2
    return 2 * _EARTH_RADIUS_M * math.asin(min(1.0, math.sqrt(a)))


def path_length_m(vertices: tuple[tuple[float, float], ...] | list[tuple[float, float]]) -> float:
    """折线各段大圆距离之和（米）。少于两点返回 0。"""
    if len(vertices) < 2:
        return 0.0
    total = 0.0
    for index in range(1, len(vertices)):
        lon0, lat0 = vertices[index - 1]
        lon1, lat1 = vertices[index]
        total += haversine_m(lon0, lat0, lon1, lat1)
    return total


def format_distance_m(meters: float) -> str:
    """把米数格式成可读距离：``12.3 m`` / ``1.25 km``。"""
    if not math.isfinite(meters) or meters < 0:
        return "—"
    if meters < 1000:
        if meters < 10:
            return f"{meters:.2f} m"
        return f"{meters:.1f} m"
    return f"{meters / 1000:.2f} km"
