"""12 月 22 日新反馈：地名勾选、铁路、河流分级、空勾选和整图留白。"""

from __future__ import annotations

from PySide6.QtGui import QImage, QPainter
from PySide6.QtCore import QRectF

from fx.features.map.infrastructure.map_context.model import ContextBundle, ContextCategory, ContextFeature
from fx.features.map.infrastructure.map_context.overpass import _category_of, parse_overpass_payload, refine_context_bundle
from fx.features.map.infrastructure.map_export import ExportOptions, render_map_image
from fx.features.map.infrastructure.map_export.renderer import _paint_legend_symbol
from fx.features.map.infrastructure.map_export.sheet_edit import (
    LegendCell,
    construction_visible_line_keys,
    construction_visible_place_keys,
    legend_cells_or_default,
    normalize_visible_line_keys,
    normalize_visible_place_keys,
)
from fx.features.map.infrastructure.ovital import GeometryKind, MapDocument, MapFeature, MapPart, SourceCrs
from fx.features.map.presentation.sheet_session import MapSheetSession
from fx.features.map.presentation.widgets.sheet_preview_canvas import ExportPreviewCanvas


def _document() -> MapDocument:
    return MapDocument(
        name="demo",
        source_format="ovkml",
        coordinate_note="测试",
        source_crs=SourceCrs.WGS84,
        features=(
            MapFeature(
                id="line/1",
                name="施工便道",
                folder="路径",
                parts=(MapPart(GeometryKind.LINE, ((105.8400, 32.4300), (105.8500, 32.4400))),),
            ),
        ),
    )


def _bundle() -> ContextBundle:
    return ContextBundle(
        features=(
            ContextFeature(
                id="node/city",
                category=ContextCategory.TOWN,
                parts=(MapPart(GeometryKind.POINT, ((105.845, 32.436),)),),
                name="广元市",
                place="city",
            ),
            ContextFeature(
                id="node/town",
                category=ContextCategory.TOWN,
                parts=(MapPart(GeometryKind.POINT, ((105.846, 32.435),)),),
                name="昭化镇",
                place="town",
            ),
            ContextFeature(
                id="node/village",
                category=ContextCategory.VILLAGE,
                parts=(MapPart(GeometryKind.POINT, ((105.844, 32.434),)),),
                name="上西坝",
                place="village",
            ),
            ContextFeature(
                id="way/rail",
                category=ContextCategory.RAILWAY,
                parts=(MapPart(GeometryKind.LINE, ((105.841, 32.431), (105.849, 32.439))),),
                name="广达线",
            ),
        ),
        bounds=(105.83, 32.42, 105.89, 32.45),
    )


def test_empty_visible_keys_hide_everything() -> None:
    """取消最后一项后，空列表表示全不显示，不能再弹回全部。"""
    assert normalize_visible_line_keys(()) == frozenset()
    assert normalize_visible_place_keys(()) == frozenset()
    assert "national" in normalize_visible_line_keys(None)
    assert "city" in normalize_visible_place_keys(None)


def test_unchecking_last_line_stays_unchecked(qapp) -> None:  # noqa: ARG001
    """图层表把最后一条线取消后，会话里不能又变成全部勾选。"""
    session = MapSheetSession("empty-keys", load_prefs=False)
    session.set_visible_line_keys(("route",))
    session.toggle_line("route", False)
    assert session.visible_line_keys == ()
    session.set_visible_place_keys(("village",))
    session.toggle_place("village", False)
    assert session.visible_place_keys == ()


def test_facts_keep_hidden_place_levels() -> None:
    """地名先进事实，显隐只决定画不画。后勾市县、乡镇时图上要能出现。"""
    result = render_map_image(
        _document(),
        _bundle(),
        ExportOptions(
            width=640,
            height=480,
            basemap=None,
            bake_overlay=False,
            show_scale_bar=False,
            visible_line_keys=construction_visible_line_keys(),
            visible_place_keys=("village",),
        ),
    )
    assert result.facts is not None
    names = {place.name for place in result.facts.places}
    assert "广元市" in names
    assert "昭化镇" in names
    assert "上西坝" in names


def test_railway_is_sleeper_line_and_keeps_name() -> None:
    """铁路用枕木符号，不再画成虚线；有名称时事实里要留下路名。"""
    result = render_map_image(
        _document(),
        _bundle(),
        ExportOptions(
            width=640,
            height=480,
            basemap=None,
            bake_overlay=False,
            show_scale_bar=False,
            visible_line_keys=construction_visible_line_keys(),
            visible_place_keys=construction_visible_place_keys(),
        ),
    )
    assert result.facts is not None
    rails = [line for line in result.facts.lines if line.key == "railway"]
    assert rails
    assert all(line.dashed is False for line in rails)
    assert any(line.label == "广达线" for line in rails)


def test_unnumbered_secondary_is_not_provincial() -> None:
    """没有 S 编号、名字里也没有省道的次干路，不能算进省道。"""
    category = _category_of({"type": "way", "tags": {"highway": "secondary", "name": "利州路"}})
    assert category is ContextCategory.COUNTY
    numbered = _category_of({"type": "way", "tags": {"highway": "secondary", "ref": "S205"}})
    assert numbered is ContextCategory.PROVINCIAL


def test_short_unnamed_river_falls_to_stream() -> None:
    """无名或过短的河道降到溪流，主干河流才留在河流层。"""
    payload = {
        "elements": [
            {
                "type": "way",
                "id": 1,
                "tags": {"waterway": "river", "name": "嘉陵江"},
                "geometry": [
                    {"lon": 105.84, "lat": 32.43},
                    {"lon": 105.86, "lat": 32.45},
                ],
            },
            {
                "type": "way",
                "id": 2,
                "tags": {"waterway": "river"},
                "geometry": [
                    {"lon": 105.841, "lat": 32.431},
                    {"lon": 105.8412, "lat": 32.4312},
                ],
            },
        ]
    }
    bundle = refine_context_bundle(parse_overpass_payload(payload))
    by_id = {feature.id: feature for feature in bundle.features}
    assert by_id["way/1"].category is ContextCategory.RIVER
    assert by_id["way/2"].category is ContextCategory.STREAM


def test_same_provincial_pieces_join() -> None:
    """同名同编号、端点相接的省道要拼成一条，避免图上一段一段断开。"""
    payload = {
        "elements": [
            {
                "type": "way",
                "id": 11,
                "tags": {"highway": "secondary", "ref": "S205", "name": "剑门关路"},
                "geometry": [
                    {"lon": 105.840, "lat": 32.430},
                    {"lon": 105.845, "lat": 32.433},
                ],
            },
            {
                "type": "way",
                "id": 12,
                "tags": {"highway": "secondary", "ref": "S205", "name": "剑门关路"},
                "geometry": [
                    {"lon": 105.845, "lat": 32.433},
                    {"lon": 105.850, "lat": 32.436},
                ],
            },
        ]
    }
    bundle = refine_context_bundle(parse_overpass_payload(payload))
    provincials = [feature for feature in bundle.features if feature.category is ContextCategory.PROVINCIAL]
    assert len(provincials) == 1
    vertices = [vertex for part in provincials[0].parts for vertex in part.vertices]
    assert (105.840, 32.430) in vertices
    assert (105.850, 32.436) in vertices


def test_legacy_legend_kinds_follow_labels() -> None:
    """旧图例把施工班组存成五角星、材料站存成房子时，要改回与图层表一致的符号。"""
    cells = legend_cells_or_default(
        (
            LegendCell("star", "施工班组", "marker", color="#d23b3b"),
            LegendCell("house", "中心材料站", "marker", color="#e0a100"),
            LegendCell("office", "项目部", "marker", color="#1565C0"),
        )
    )
    by_label = {cell.label: cell.kind for cell in cells}
    assert by_label["施工班组"] == "team"
    assert by_label["中心材料站"] == "material"


def test_route_legend_is_plain_line(qapp) -> None:  # noqa: ARG001
    """线路路径图例只画红线，不再加一截竖线。"""
    image = QImage(80, 40, QImage.Format.Format_ARGB32)
    image.fill(0)
    painter = QPainter(image)
    _paint_legend_symbol(painter, "route", "#d23b3b", QRectF(4, 4, 72, 32), 2.0)
    painter.end()
    mid_x = 40
    ink = 0
    for y in range(40):
        color = image.pixelColor(mid_x, y)
        if color.alpha() > 0 and color.red() > 150:
            ink += 1
    assert ink <= 6


def test_preview_fit_leaves_vertical_gap(qapp) -> None:  # noqa: ARG001
    """整图放进预览时，上下要留一点空隙。"""
    canvas = ExportPreviewCanvas()
    canvas.resize(800, 600)
    image = QImage(800, 600, QImage.Format.Format_ARGB32)
    image.fill(0xFFFFFFFF)
    canvas.set_sheet(image, "", None)
    canvas.show()
    qapp.processEvents()
    canvas._fit()
    drawn_h = canvas._image.height() * canvas._scale
    assert drawn_h < canvas.height() - 8
    canvas.close()
