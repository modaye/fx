"""把用户点下的控制点收成平滑曲线。

曲线只在落库时加密：画布和导出都按折线连这些加密点，不必再各写一套样条。
控制点少于三个时退回折线，两点本来就是直线。
"""

from __future__ import annotations

__all__ = ["smooth_curve"]

_SAMPLES_PER_SPAN = 8
"""相邻控制点之间插入的点数。8 段在施工图尺度上已经看不出折角。"""


def smooth_curve(
    points: tuple[tuple[float, float], ...] | list[tuple[float, float]],
    *,
    samples_per_span: int = _SAMPLES_PER_SPAN,
) -> tuple[tuple[float, float], ...]:
    """
    用 Catmull-Rom 样条把控制点收成曲线点列。

    参数:
        points: ``(经度, 纬度)`` 控制点，至少两点。
        samples_per_span: 每一段插入多少个采样点。

    返回:
        含首尾控制点的加密点列。控制点不足三个时原样返回。
    """
    controls = tuple(points)
    if len(controls) < 3:
        return controls
    samples = max(2, int(samples_per_span))
    padded = (controls[0], *controls, controls[-1])
    out: list[tuple[float, float]] = [controls[0]]
    for index in range(1, len(padded) - 2):
        p0 = padded[index - 1]
        p1 = padded[index]
        p2 = padded[index + 1]
        p3 = padded[index + 2]
        for step in range(1, samples + 1):
            t = step / samples
            out.append(_catmull_rom(p0, p1, p2, p3, t))
    return tuple(out)


def _catmull_rom(
    p0: tuple[float, float],
    p1: tuple[float, float],
    p2: tuple[float, float],
    p3: tuple[float, float],
    t: float,
) -> tuple[float, float]:
    """一段 Catmull-Rom。``t`` 从 0 到 1，落在 ``p1`` 与 ``p2`` 之间。"""
    t2 = t * t
    t3 = t2 * t
    lon = 0.5 * (
        (2 * p1[0])
        + (-p0[0] + p2[0]) * t
        + (2 * p0[0] - 5 * p1[0] + 4 * p2[0] - p3[0]) * t2
        + (-p0[0] + 3 * p1[0] - 3 * p2[0] + p3[0]) * t3
    )
    lat = 0.5 * (
        (2 * p1[1])
        + (-p0[1] + p2[1]) * t
        + (2 * p0[1] - 5 * p1[1] + 4 * p2[1] - p3[1]) * t2
        + (-p0[1] + 3 * p1[1] - 3 * p2[1] + p3[1]) * t3
    )
    return lon, lat
