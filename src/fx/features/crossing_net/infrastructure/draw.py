"""把跨越封网几何写入 ``cadcore.CadDocument``。"""

from __future__ import annotations

from dataclasses import dataclass

from loguru import logger

from fx.features.crossing_net.domain.crossing_net import (
    CrossingNetPrefs,
    CrossingPointKind,
    LAYER_ANCHOR,
    LAYER_BEARING,
    LAYER_CONTROL,
    LAYER_HANGER,
    LAYER_LABEL,
    LAYER_PLAN,
    LAYER_SYMBOL,
    XY,
    build_plan_projection,
    clearance_height,
    dim_line_offset_point,
    distance_between,
    drawing_span,
    drawing_text_height,
    field_for_kind,
    inconsistent_draw_points,
    missing_required_points,
    normalize_prefs,
    point_on_polyline_at_distance,
    polyline_length,
    sample_bearing_curve,
    sample_hanger_segments,
    sling_ticks,
    support_pulley_symbols,
)
from fx.features.crossing_net.infrastructure.points_store import CrossingPointsTable

_LOG = "[crossing-net]"

_CONTROL_KINDS = (
    CrossingPointKind.CONTROL_A,
    CrossingPointKind.CONTROL_B,
    CrossingPointKind.CONTROL_C,
    CrossingPointKind.CONTROL_D,
    CrossingPointKind.CONTROL_E,
)


@dataclass(frozen=True, slots=True)
class CrossingNetDrawResult:
    """一次绘制的摘要。"""

    ok: bool
    message: str
    curve_points: int = 0
    line_count: int = 0
    hanger_count: int = 0
    label_count: int = 0
    symbol_count: int = 0
    plan_drawn: bool = False


def draw_crossing_net(
    document: object,
    table: CrossingPointsTable,
    prefs: CrossingNetPrefs,
) -> CrossingNetDrawResult:
    """在文档上绘制承锚、承载索、吊索、间隙与距离标注。

    调用方应已基于初始图的**副本**打开文档；本函数只追加实体。
    """
    prefs = normalize_prefs(prefs)
    missing = missing_required_points(table.points)
    if missing:
        labels = "、".join(f.label for f in missing)
        return CrossingNetDrawResult(False, f"缺少必填点位：{labels}")
    mismatch = inconsistent_draw_points(table.points)
    if mismatch:
        return CrossingNetDrawResult(False, mismatch)

    left = table.points[CrossingPointKind.LEFT_SUPPORT]
    right = table.points[CrossingPointKind.RIGHT_SUPPORT]
    control = table.points.get(CrossingPointKind.CONTROL_A)

    _ensure_layers(document)
    document.begin_edit(False)  # type: ignore[attr-defined]
    curve: list[XY] = []
    line_count = 0
    hanger_count = 0
    label_count = 0
    symbol_count = 0
    plan_drawn = False
    try:
        sag = table.bearing_sag if table.bearing_sag and table.bearing_sag > 0 else prefs.bearing_sag
        curve = sample_bearing_curve(
            left,
            right,
            control=control,
            sample_count=prefs.curve_sample_count,
            sag=sag if sag and sag > 0 else None,
        )
        _paint(
            document,
            document.add_polyline(  # type: ignore[attr-defined]
                [(p.x, p.y) for p in curve],
                False,
                LAYER_BEARING,
            ),
            LAYER_BEARING,
        )

        line_count += _add_line(
            document,
            table.points[CrossingPointKind.LEFT_BEARING_ANCHOR],
            left,
            LAYER_ANCHOR,
        )
        line_count += _add_line(
            document,
            table.points[CrossingPointKind.RIGHT_BEARING_ANCHOR],
            right,
            LAYER_ANCHOR,
        )

        if prefs.draw_hangers:
            hangers = sample_hanger_segments(
                curve,
                spacing=prefs.hanger_spacing,
                left_net=table.points.get(CrossingPointKind.LEFT_NET_ANCHOR),
                right_net=table.points.get(CrossingPointKind.RIGHT_NET_ANCHOR),
                drop=prefs.hanger_drop,
            )
            for top, bottom in hangers:
                hanger_count += _add_line(document, top, bottom, LAYER_HANGER)

        span = drawing_span(left, right)
        height = drawing_text_height(
            scale_x=table.scale_x,
            target_paper_mm=prefs.target_paper_text_mm,
            reference_plot_scale=prefs.reference_plot_scale,
            span=span,
        )
        for kind, point in table.points.items():
            # 用小圆代替 CAD 点。点样式会随 PDSIZE 变得很大，图上只剩一个大标记。
            radius = max(height * 0.18, span * 0.004)
            _paint(
                document,
                document.add_circle(point.x, point.y, radius, LAYER_CONTROL),  # type: ignore[attr-defined]
                LAYER_CONTROL,
            )
            label = field_for_kind(kind).label
            _paint(
                document,
                document.add_text(  # type: ignore[attr-defined]
                    point.x,
                    point.y + height * 0.3,
                    height,
                    label,
                    0.0,
                    LAYER_LABEL,
                ),
                LAYER_LABEL,
            )
            label_count += 1

        if prefs.draw_clearance_labels:
            label_count += _draw_clearance_labels(document, table, curve, height)

        if prefs.draw_tower_distance:
            label_count += _draw_tower_distance(document, table, height)

        if prefs.draw_rope_labels:
            label_count += _draw_rope_labels(document, table, curve, height)

        if prefs.draw_support_symbols:
            symbol_count += _draw_support_symbols(document, left, right, height)

        if prefs.draw_plan_projection:
            plan_drawn = _draw_plan_projection(document, table, left, right, height, prefs)
    finally:
        document.end_edit()  # type: ignore[attr-defined]

    logger.info(
        "{} 绘图完成 span={} curve={} lines={} hangers={} labels={} symbols={} plan={}",
        _LOG,
        table.span_name,
        len(curve),
        line_count,
        hanger_count,
        label_count,
        symbol_count,
        plan_drawn,
    )
    return CrossingNetDrawResult(
        True,
        "绘图完成",
        curve_points=len(curve),
        line_count=line_count,
        hanger_count=hanger_count,
        label_count=label_count,
        symbol_count=symbol_count,
        plan_drawn=plan_drawn,
    )


def add_distance_dimension(
    document: object,
    a: XY,
    b: XY,
    *,
    layer: str = LAYER_LABEL,
    manage_edit: bool = True,
) -> bool:
    """在两点间加对齐尺寸标注。"""
    if manage_edit:
        document.begin_edit(False)  # type: ignore[attr-defined]
    try:
        return _add_dim_aligned(document, a, b, layer)
    finally:
        if manage_edit:
            document.end_edit()  # type: ignore[attr-defined]


def _add_dim_aligned(document: object, a: XY, b: XY, layer: str) -> bool:
    line_pos = dim_line_offset_point(a, b)
    handle = document.add_dim_aligned(  # type: ignore[attr-defined]
        (a.x, a.y),
        (b.x, b.y),
        (line_pos.x, line_pos.y),
        layer,
    )
    _paint(document, handle, layer)
    return handle is not None


def _draw_clearance_labels(
    document: object,
    table: CrossingPointsTable,
    curve: list[XY],
    height: float,
) -> int:
    count = 0
    for kind in _CONTROL_KINDS:
        point = table.points.get(kind)
        if point is None:
            continue
        clearance = clearance_height(point, curve)
        if clearance is None:
            continue
        text = f"H={clearance:.1f}"
        _paint(
            document,
            document.add_text(  # type: ignore[attr-defined]
                point.x + height * 0.2,
                point.y - height * 1.2,
                height,
                text,
                0.0,
                LAYER_LABEL,
            ),
            LAYER_LABEL,
        )
        # 竖直示意线：控制点到索上最近点
        nearest = min(curve, key=lambda p: abs(p.x - point.x))
        _add_line(document, point, nearest, LAYER_LABEL)
        count += 1
    return count


def _draw_rope_labels(
    document: object,
    table: CrossingPointsTable,
    curve: list[XY],
    height: float,
) -> int:
    """沿承载索标注表中已有数值的索力文字（只读，空值不画）。"""
    if not table.rope_tensions or len(curve) < 2:
        return 0
    length = polyline_length(curve)
    count = 0
    for item in table.rope_tensions:
        distance = length * min(1.0, max(0.0, item.field.curve_t))
        anchor = point_on_polyline_at_distance(curve, distance)
        if anchor is None:
            continue
        text = item.display_text()
        _paint(
            document,
            document.add_text(  # type: ignore[attr-defined]
                anchor.x,
                anchor.y + height * 0.8,
                height,
                text,
                0.0,
                LAYER_LABEL,
            ),
            LAYER_LABEL,
        )
        count += 1
    return count


def _draw_tower_distance(
    document: object,
    table: CrossingPointsTable,
    height: float,
) -> int:
    left = table.points.get(CrossingPointKind.LEFT_TOWER)
    right = table.points.get(CrossingPointKind.RIGHT_TOWER)
    if left is None or right is None:
        return 0
    ok = _add_dim_aligned(document, left, right, LAYER_LABEL)
    if not ok:
        # 回退为文字标注距离
        mid = XY((left.x + right.x) / 2.0, (left.y + right.y) / 2.0)
        dist = distance_between(left, right)
        _paint(
            document,
            document.add_text(  # type: ignore[attr-defined]
                mid.x,
                mid.y + height,
                height,
                f"L={dist:.1f}",
                0.0,
                LAYER_LABEL,
            ),
            LAYER_LABEL,
        )
    return 1


def _draw_support_symbols(
    document: object,
    left: XY,
    right: XY,
    height: float,
) -> int:
    """承托点滑车圆 + 钢丝套短斜线。"""
    radius = max(height * 0.6, 0.2)
    count = 0
    for symbol in support_pulley_symbols(left, right, radius=radius):
        handle = document.add_circle(  # type: ignore[attr-defined]
            symbol.center.x,
            symbol.center.y,
            symbol.radius,
            LAYER_SYMBOL,
        )
        if handle is not None:
            _paint(document, handle, LAYER_SYMBOL)
            count += 1
        for a, b in sling_ticks(symbol.center, symbol.radius):
            count += _add_line(document, a, b, LAYER_SYMBOL)
    return count


def _draw_plan_projection(
    document: object,
    table: CrossingPointsTable,
    left: XY,
    right: XY,
    height: float,
    prefs: CrossingNetPrefs,
) -> bool:
    """断面下方左右网带简化投影（交叉示意）。"""
    plan = build_plan_projection(
        left,
        right,
        table.points.get(CrossingPointKind.LEFT_NET_ANCHOR),
        table.points.get(CrossingPointKind.RIGHT_NET_ANCHOR),
        offset_ratio=prefs.plan_offset_ratio,
    )
    # 左网带：四边形边
    _add_line(document, plan.left_band[0], plan.left_band[2], LAYER_PLAN)
    _add_line(document, plan.left_band[1], plan.left_band[3], LAYER_PLAN)
    _add_line(document, plan.left_band[0], plan.left_band[1], LAYER_PLAN)
    _add_line(document, plan.left_band[2], plan.left_band[3], LAYER_PLAN)
    # 右网带
    _add_line(document, plan.right_band[0], plan.right_band[2], LAYER_PLAN)
    _add_line(document, plan.right_band[1], plan.right_band[3], LAYER_PLAN)
    _add_line(document, plan.right_band[0], plan.right_band[1], LAYER_PLAN)
    _add_line(document, plan.right_band[2], plan.right_band[3], LAYER_PLAN)
    if plan.cross_point is not None:
        # 交叉点也用小圆。CAD 点会按 PDSIZE 画出大标记。
        mark = max(height * 0.12, 0.15)
        _paint(
            document,
            document.add_circle(  # type: ignore[attr-defined]
                plan.cross_point.x,
                plan.cross_point.y,
                mark,
                LAYER_PLAN,
            ),
            LAYER_PLAN,
        )
    _paint(
        document,
        document.add_text(  # type: ignore[attr-defined]
            plan.label_at.x,
            plan.label_at.y,
            height,
            "平面投影（示意）",
            0.0,
            LAYER_PLAN,
        ),
        LAYER_PLAN,
    )
    return True


#: 封网图层 ACI 色：承载索/承锚黄，吊索/控制点红，投影青。
_LAYER_COLORS: dict[str, int] = {
    LAYER_BEARING: 2,
    LAYER_ANCHOR: 2,
    LAYER_HANGER: 1,
    LAYER_LABEL: 2,
    LAYER_CONTROL: 1,
    LAYER_SYMBOL: 2,
    LAYER_PLAN: 4,
}


def _ensure_layers(document: object) -> None:
    for name, color in _LAYER_COLORS.items():
        try:
            document.add_layer(name, color)  # type: ignore[attr-defined]
        except Exception:  # noqa: BLE001
            continue


def _paint(document: object, handle: object, layer: str) -> None:
    """按图层约定给新实体上色。``add_layer`` 目前不会真正改图层色。"""
    if handle is None:
        return
    color = _LAYER_COLORS.get(layer)
    if color is None:
        return
    try:
        document.set_entity_color_index(handle, color)  # type: ignore[attr-defined]
    except Exception:  # noqa: BLE001
        return


def _add_line(document: object, a: XY, b: XY, layer: str) -> int:
    handle = document.add_line(a.x, a.y, b.x, b.y, layer)  # type: ignore[attr-defined]
    if handle is None:
        return 0
    _paint(document, handle, layer)
    return 1


__all__ = ["CrossingNetDrawResult", "add_distance_dimension", "draw_crossing_net"]
