"""可疑坐标识别：明显不像图纸绝对坐标的点位要标出来。

对应用户更新后的 date.xlsx：除 N159-N160 外，其余档号的承锚点全是同一个
``(4.639, 8.021)``，像公式算出的相对偏移。它们会被绘图前校验拦下，
但在面板上原本显示成"已拾取"，容易误判。
"""

from __future__ import annotations

from fx.features.crossing_net.domain.crossing_net import (
    CrossingPointKind,
    SUSPICIOUS_COORD_ABS,
    XY,
    suspicious_point_kinds,
)


def _points(**kwargs: tuple[float, float]) -> dict[CrossingPointKind, XY]:
    return {CrossingPointKind[key.upper()]: XY(x, y) for key, (x, y) in kwargs.items()}


def test_normal_drawing_points_are_not_flagged() -> None:
    """正常图纸坐标不会被标成可疑。"""
    points = _points(
        left_tower=(855.79, 256.35),
        left_support=(855.067, 256.172),
        right_tower=(950.79, 325.55),
        right_support=(950.79, 325.55),
        left_bearing_anchor=(849.602, 189.062),
        right_bearing_anchor=(968.315, 214.553),
    )
    assert suspicious_point_kinds(points) == ()


def test_tiny_relative_value_is_flagged() -> None:
    """只有承锚点、值是小相对数时标为可疑。"""
    points = _points(left_bearing_anchor=(4.639, 8.021))
    assert CrossingPointKind.LEFT_BEARING_ANCHOR in suspicious_point_kinds(points)


def test_far_anchor_is_flagged_against_tower() -> None:
    """有塔挂点作参照时，离塔过远的点也标出来。"""
    points = _points(
        left_tower=(855.79, 256.35),
        right_tower=(950.79, 325.55),
        left_bearing_anchor=(4.639, 8.021),
    )
    flagged = suspicious_point_kinds(points)
    assert CrossingPointKind.LEFT_BEARING_ANCHOR in flagged
    assert CrossingPointKind.LEFT_TOWER not in flagged
    assert CrossingPointKind.RIGHT_TOWER not in flagged


def test_empty_points_return_nothing() -> None:
    """没有点位时不报可疑。"""
    assert suspicious_point_kinds({}) == ()


def test_threshold_is_reasonable() -> None:
    """阈值要有意义：能区分相对偏移与图纸绝对坐标。"""
    assert SUSPICIOUS_COORD_ABS >= 10
    assert SUSPICIOUS_COORD_ABS <= 1000
