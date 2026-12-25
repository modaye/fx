"""跨越封网领域：路径匹配、曲线采样、字高公式。"""

from __future__ import annotations

import pytest

from fx.features.crossing_net.domain.crossing_net import (
    HEADER_GUIDE_ROPE_TON,
    CrossingNetPrefs,
    CrossingPointKind,
    RopeTensionField,
    RopeTensionValue,
    XY,
    build_plan_projection,
    clearance_height,
    drawing_text_height,
    format_rope_label,
    inconsistent_draw_points,
    match_scene_from_names,
    missing_required_points,
    normalize_prefs,
    result_docx_filename,
    result_dwg_filename,
    sample_bearing_curve,
    sample_hanger_segments,
    sling_ticks,
    support_pulley_symbols,
)
from fx.domain.scene_rules import (
    DEFAULT_SCENE_RULES,
    FEATURE_CROSSING_NET_PANEL,
    FEATURE_GENERAL_PLAN_HINT,
    FEATURE_OVITAL_MAP_TOOLS,
    RULE_GENERAL_PLAN,
    SceneRule,
    enrich_scene_rules,
    features_for_hit,
    match_nearest_scene,
)


def test_match_scene_accepts_default_tree() -> None:
    match = match_scene_from_names(
        ["工程", "跨越封网", "N159-N160", "初始"],
        CrossingNetPrefs(),
        ancestor_ids_root_to_leaf=["a", "b", "c", "d"],
        dwg_node_id="dwg1",
    )
    assert match.matched
    assert match.span_name == "N159-N160"
    assert match.role == "source"
    assert match.span_folder_id == "c"
    assert match.role_folder_id == "d"


def test_match_scene_rejects_wrong_role_folder() -> None:
    match = match_scene_from_names(
        ["跨越封网", "N1-N2", "草稿"],
        CrossingNetPrefs(),
    )
    assert not match.matched
    assert "初始" in match.reason


def test_match_scene_respects_renamed_scene_folder() -> None:
    prefs = CrossingNetPrefs(scene_folder_name="封网施工")
    match = match_scene_from_names(
        ["封网施工", "A-B", "结果"],
        prefs,
    )
    assert match.matched
    assert match.role == "result"


def test_sample_bearing_curve_endpoints_and_count() -> None:
    left = XY(0.0, 10.0)
    right = XY(100.0, 20.0)
    points = sample_bearing_curve(left, right, sample_count=20)
    assert len(points) == 20
    assert points[0].x == left.x and points[0].y == left.y
    assert abs(points[-1].x - right.x) < 1e-9
    assert abs(points[-1].y - right.y) < 1e-9
    # 默认下垂：跨中应低于弦线中点
    mid_chord_y = (left.y + right.y) / 2
    assert points[10].y < mid_chord_y


def test_sample_bearing_curve_sags_toward_control_without_crossing_it() -> None:
    left = XY(0.0, 0.0)
    right = XY(100.0, 0.0)
    control = XY(50.0, -20.0)
    points = sample_bearing_curve(left, right, control=control, sample_count=21, sag=8.0)
    mid = points[10]
    assert abs(mid.x - 50.0) < 1e-6
    assert mid.y < 0.0
    assert abs(mid.y - (-8.0)) < 1e-6
    assert abs(mid.y - control.y) > 1.0


def test_drawing_text_height_scales_with_drawing_scale() -> None:
    h1 = drawing_text_height(scale_x=100.0, target_paper_mm=3.0, reference_plot_scale=100.0)
    h2 = drawing_text_height(scale_x=200.0, target_paper_mm=3.0, reference_plot_scale=100.0)
    assert h1 == 3.0
    assert h2 == 6.0


def test_drawing_text_height_clamps_route_scale_to_span() -> None:
    """放线图比例 10000 不能把字高抬到几百，否则滑车会盖住整档。"""
    raw = drawing_text_height(scale_x=10000.0, target_paper_mm=3.0, reference_plot_scale=100.0)
    clamped = drawing_text_height(
        scale_x=10000.0,
        target_paper_mm=3.0,
        reference_plot_scale=100.0,
        span=95.0,
    )
    kept = drawing_text_height(
        scale_x=100.0,
        target_paper_mm=3.0,
        reference_plot_scale=100.0,
        span=110.0,
    )
    assert raw == 300.0
    assert clamped == pytest.approx(95.0 * 0.035)
    assert kept == 3.0


def test_inconsistent_draw_points_rejects_support_far_from_towers() -> None:
    points = {
        CrossingPointKind.LEFT_TOWER: XY(855.790, 256.350),
        CrossingPointKind.RIGHT_TOWER: XY(950.790, 325.550),
        CrossingPointKind.LEFT_SUPPORT: XY(-0.039, -9.771),
        CrossingPointKind.RIGHT_SUPPORT: XY(950.790, 325.550),
        CrossingPointKind.LEFT_BEARING_ANCHOR: XY(849.602, 189.06),
        CrossingPointKind.RIGHT_BEARING_ANCHOR: XY(958.315, 214.553),
    }
    reason = inconsistent_draw_points(points)
    assert reason is not None
    assert "承托" in reason


def test_inconsistent_draw_points_accepts_n159_video_points() -> None:
    points = {
        CrossingPointKind.LEFT_TOWER: XY(855.790, 256.35),
        CrossingPointKind.RIGHT_TOWER: XY(950.786, 325.55),
        CrossingPointKind.LEFT_SUPPORT: XY(855.790, 256.35),
        CrossingPointKind.RIGHT_SUPPORT: XY(950.786, 325.55),
        CrossingPointKind.LEFT_BEARING_ANCHOR: XY(849.602, 189.06),
        CrossingPointKind.RIGHT_BEARING_ANCHOR: XY(958.315, 214.55),
    }
    assert inconsistent_draw_points(points) is None


def test_missing_required_points() -> None:
    missing = missing_required_points({})
    assert {f.kind for f in missing} >= {
        CrossingPointKind.LEFT_SUPPORT,
        CrossingPointKind.RIGHT_SUPPORT,
        CrossingPointKind.LEFT_BEARING_ANCHOR,
        CrossingPointKind.RIGHT_BEARING_ANCHOR,
        CrossingPointKind.LEFT_TOWER,
        CrossingPointKind.RIGHT_TOWER,
    }


def test_result_dwg_filename_and_normalize() -> None:
    prefs = normalize_prefs(CrossingNetPrefs(curve_sample_count=1, max_control_points=9))
    assert prefs.curve_sample_count == 3
    assert prefs.max_control_points == 5
    assert result_dwg_filename("N159-N160", prefs) == "N159-N160.dwg"
    assert result_docx_filename(prefs) == "封网示意图.docx"


def test_sample_hanger_segments_with_net_anchors() -> None:
    curve = [XY(float(x), 10.0) for x in range(0, 101, 5)]
    left_net = XY(25.0, 0.0)
    right_net = XY(75.0, 0.0)
    segs = sample_hanger_segments(
        curve,
        spacing=10.0,
        left_net=left_net,
        right_net=right_net,
        drop=8.0,
    )
    full = sample_hanger_segments(curve, spacing=10.0, left_net=None, right_net=None, drop=8.0)
    assert len(segs) >= 2
    assert len(segs) < len(full)
    assert all(24.0 <= top.x <= 76.0 for top, _bottom in segs)
    first_top, first_bottom = segs[0]
    last_top, last_bottom = segs[-1]
    assert first_top.x < last_top.x
    assert first_bottom.x == pytest.approx(25.0 + (first_top.x - 25.0), abs=1.0)
    assert last_bottom.x > first_bottom.x
    assert first_bottom.y <= first_top.y
    assert first_bottom.x >= 24.0
    assert last_bottom.x <= 76.0


def test_sample_hanger_segments_project_net_anchors_below_curve() -> None:
    """网锚低于承载索时，吊索仍只挂在左右网锚之间。"""
    left = XY(855.790, 256.35)
    right = XY(950.786, 325.55)
    curve = sample_bearing_curve(
        left,
        right,
        control=XY(898.888, 220.28),
        sample_count=21,
        sag=8.0,
    )
    left_net = XY(869.447, 201.00)
    right_net = XY(922.888, 202.17)
    segs = sample_hanger_segments(
        curve,
        spacing=5.0,
        left_net=left_net,
        right_net=right_net,
        drop=8.0,
    )
    full = sample_hanger_segments(curve, spacing=5.0, left_net=None, right_net=None, drop=8.0)
    assert segs
    assert len(segs) < len(full)
    tops = [top.x for top, _bottom in segs]
    assert min(tops) >= left_net.x - 6.0
    assert max(tops) <= right_net.x + 6.0
    assert min(tops) > left.x + 8.0
    first_top, first_bottom = segs[0]
    last_top, last_bottom = segs[-1]
    assert first_top.x < last_top.x
    assert abs(first_bottom.x - left_net.x) < 6.0
    assert abs(last_bottom.x - right_net.x) < 6.0
    assert first_bottom.y < first_top.y
    assert last_bottom.y < last_top.y
    assert first_bottom.y == pytest.approx(left_net.y, abs=0.2)


def test_clearance_height_positive_when_curve_above() -> None:
    curve = [XY(0, 20), XY(50, 15), XY(100, 20)]
    h = clearance_height(XY(50, 5), curve)
    assert h is not None
    assert abs(h - 10.0) < 1e-9


def test_rope_tension_display_text() -> None:
    field = RopeTensionField(HEADER_GUIDE_ROPE_TON, "导引绳", 0.28)
    assert RopeTensionValue(field, 2.41).display_text() == "导引绳 2.41吨"
    assert format_rope_label("导线", 2.0) == "导线 2吨"


def test_support_pulley_and_sling_ticks() -> None:
    left, right = support_pulley_symbols(XY(0, 10), XY(100, 10), radius=2.0)
    assert left.center == XY(0, 10)
    assert right.radius == 2.0
    ticks = sling_ticks(left.center, left.radius)
    assert len(ticks) == 2


def test_build_plan_projection_crosses() -> None:
    plan = build_plan_projection(
        XY(0, 10),
        XY(100, 10),
        XY(10, 0),
        XY(90, 0),
        offset_ratio=0.35,
    )
    assert plan.cross_point is not None
    assert plan.cross_point.x == 50.0
    assert plan.label_at.y < plan.cross_point.y


def test_match_nearest_scene_prefers_leaf() -> None:
    hit = match_nearest_scene(
        ["工程", "跨越封网", "总平面图", "布置"],
        DEFAULT_SCENE_RULES,
    )
    assert hit is not None
    assert hit.rule.rule_id == RULE_GENERAL_PLAN
    assert FEATURE_GENERAL_PLAN_HINT in features_for_hit(hit)
    assert FEATURE_OVITAL_MAP_TOOLS in features_for_hit(hit)
    assert FEATURE_CROSSING_NET_PANEL not in features_for_hit(hit)


def test_enrich_scene_rules_adds_builtin_features() -> None:
    """旧 QSettings 缺新 feature 时，读入后应并上内置开关。"""
    stale = (
        SceneRule(
            rule_id=RULE_GENERAL_PLAN,
            folder_name="总平面图",
            label="总平面图",
            feature_ids=(FEATURE_GENERAL_PLAN_HINT,),
        ),
    )
    enriched = enrich_scene_rules(stale)
    features = {f for rule in enriched if rule.rule_id == RULE_GENERAL_PLAN for f in rule.feature_ids}
    assert FEATURE_GENERAL_PLAN_HINT in features
    assert FEATURE_OVITAL_MAP_TOOLS in features
