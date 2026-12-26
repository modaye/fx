"""12 月用户反馈的地图出图回归。

覆盖框选裁剪、国道/省道拆分、说明字号、周边取数开关，以及手绘折线的长度开关。
"""

from __future__ import annotations

from PySide6.QtCore import QPointF
from PySide6.QtGui import QImage, QPainter

from fx.features.map.infrastructure.map_annotations.model import AnnotationDocument, LineAnnotation
from fx.features.map.infrastructure.map_context.model import ContextCategory
from fx.features.map.infrastructure.map_context.overpass import _category_of, _national_or_provincial
from fx.features.map.infrastructure.map_export import ExportOptions, ImageFormat, render_map_image
from fx.features.map.infrastructure.map_export.renderer import (
    _build_view,
    _is_main_line_name,
    _note_layout,
    clip_polyline_to_bounds,
    clip_polyline_to_quad,
    layout_sheet_labels,
    paint_note_block,
    sheet_frame,
    viewport_pixel_rect,
)
from fx.features.map.infrastructure.map_export.sheet_edit import SheetFacts, SheetPlace, SheetView
from fx.features.map.infrastructure.map_export.sheet_edit import category_line_key, construction_visible_line_keys
from fx.features.map.infrastructure.ovital import GeometryKind, MapDocument, MapFeature, MapPart, SourceCrs
from fx.features.map.presentation.dialogs.export_settings_dialog import MapExportSettings
from fx.features.map.presentation.widgets.annotation_controller import AnnotationController
from fx.features.map.presentation.widgets.sheet_preview_canvas import ExportPreviewCanvas


def _document() -> MapDocument:
    """一条落在框选范围内的项目线。"""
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


def test_clip_polyline_keeps_only_inside_segment() -> None:
    """横穿框选的路只留下框内那一截。"""
    pieces = clip_polyline_to_bounds(
        [(0.0, 5.0), (10.0, 5.0), (20.0, 5.0)],
        (4.0, 0.0, 12.0, 10.0),
    )
    assert len(pieces) == 1
    assert pieces[0][0][0] == 4.0
    assert pieces[0][-1][0] == 12.0


def test_national_and_provincial_split_by_ref() -> None:
    """G 编号进国道，S 编号进省道，图例键也分开。"""
    assert _national_or_provincial({"ref": "G108"}, "primary") is ContextCategory.NATIONAL
    assert _national_or_provincial({"ref": "S101", "name": "省道"}, "primary") is ContextCategory.PROVINCIAL
    assert _category_of({"type": "way", "tags": {"highway": "secondary", "ref": "S205"}}) is ContextCategory.PROVINCIAL
    assert category_line_key(ContextCategory.NATIONAL) == "national"
    assert category_line_key(ContextCategory.PROVINCIAL) == "provincial"
    assert category_line_key(ContextCategory.ARTERIAL) == "national"
    assert "national" in construction_visible_line_keys()
    assert "provincial" in construction_visible_line_keys()


def test_note_font_size_changes_layout(qapp) -> None:  # noqa: ARG001
    """说明字号加大后，说明块跟着变高。"""
    small = _note_layout("工程简要说明", "正文一行", "Microsoft YaHei", 960, heading_px=14, body_px=10)
    large = _note_layout("工程简要说明", "正文一行", "Microsoft YaHei", 960, heading_px=28, body_px=22)
    assert large[5] > small[5]
    image = QImage(960, 720, QImage.Format.Format_ARGB32)
    image.fill(0)
    painter = QPainter(image)
    size = paint_note_block(
        painter,
        "工程简要说明",
        "正文",
        "Microsoft YaHei",
        960,
        heading_px=22,
        body_px=16,
        sheet_height=720,
    )
    painter.end()
    assert size.height() > 20


def test_fetch_surroundings_follows_left_legend() -> None:
    """图层表关掉全部周边线且没有地名时，不再去取周边要素。"""
    settings = MapExportSettings(
        width=1600,
        height=1200,
        image_format=ImageFormat.PNG,
        basemap=None,
        overlay=None,
        include_context=True,
        show_labels=True,
        show_legend=True,
        show_scale_bar=False,
        title="测试",
        visible_line_keys=("kv", "route"),
        visible_place_keys=(),
    )
    assert settings.fetch_surroundings is False
    kept = MapExportSettings(
        width=1600,
        height=1200,
        image_format=ImageFormat.PNG,
        basemap=None,
        overlay=None,
        include_context=True,
        show_labels=True,
        show_legend=True,
        show_scale_bar=False,
        title="测试",
        visible_line_keys=("kv", "national"),
        visible_place_keys=(),
    )
    assert kept.fetch_surroundings is True


def test_viewport_clips_project_line_outside_selection(qapp) -> None:  # noqa: ARG001
    """框选范围外的项目线不进入平面图事实。"""
    document = MapDocument(
        name="demo",
        source_format="ovkml",
        coordinate_note="测试",
        source_crs=SourceCrs.WGS84,
        features=(
            MapFeature(
                id="line/in",
                name="框内",
                folder="路径",
                parts=(MapPart(GeometryKind.LINE, ((105.8410, 32.4310), (105.8450, 32.4350))),),
            ),
            MapFeature(
                id="line/out",
                name="框外",
                folder="路径",
                parts=(MapPart(GeometryKind.LINE, ((105.9000, 32.5000), (105.9100, 32.5100))),),
            ),
        ),
    )
    from fx.features.map.infrastructure.ovital.projection import WebMercatorProjector

    projector = WebMercatorProjector(SourceCrs.WGS84)
    west, south = projector.project_one(105.8380, 32.4280)
    east, north = projector.project_one(105.8520, 32.4420)
    result = render_map_image(
        document,
        None,
        ExportOptions(
            width=640,
            height=480,
            basemap=None,
            bake_overlay=False,
            show_scale_bar=False,
            viewport=(min(west, east), min(south, north), max(west, east), max(south, north)),
        ),
    )
    assert result.facts is not None
    sources = {line.source_id for line in result.facts.lines}
    assert "line/in" in sources
    assert "line/out" not in sources


class _StubCanvas:
    """标注控制器只要画布能报尺寸、做坐标变换。"""

    def __init__(self) -> None:
        self._width = 400
        self._height = 300

    def width(self) -> int:
        return self._width

    def height(self) -> int:
        return self._height

    def update(self) -> None:
        return None

    def world_to_screen(self, x: float, y: float) -> QPointF:
        return QPointF(x, y)

    def screen_to_world(self, x: float, y: float) -> tuple[float, float]:
        return x, y


def test_annotation_line_can_hide_length(qapp) -> None:  # noqa: ARG001
    """手绘线可以关掉长度标注，点选长度文字仍能命中这条线。"""
    canvas = _StubCanvas()

    def project(lon: float, lat: float) -> tuple[float, float]:
        return lon, lat

    def unproject(x: float, y: float) -> tuple[float, float]:
        return x, y

    controller = AnnotationController(canvas, project, unproject)
    line = LineAnnotation(
        id="L1",
        vertices=((10.0, 20.0), (80.0, 20.0)),
        show_length=True,
    )
    controller.document.replace_line(line)
    assert controller.hit_test(QPointF(45.0, 20.0)) == "L1"
    assert controller.replace_line(
        LineAnnotation(id="L1", vertices=line.vertices, show_length=False, color="#1565C0", width_px=3.0)
    )
    assert controller.document.find_line("L1") is not None
    assert controller.document.find_line("L1").show_length is False
    assert controller.hit_test(QPointF(45.0, 20.0)) == "L1"


def test_preview_overlays_annotation_line_instead_of_baking(qapp) -> None:  # noqa: ARG001
    """预览关掉烘焙后，手绘线仍以可编辑对象叠在图幅上。"""
    result = render_map_image(
        _document(),
        None,
        ExportOptions(
            width=640,
            height=480,
            basemap=None,
            bake_overlay=False,
            bake_annotation_lines=False,
            show_scale_bar=False,
            annotations=AnnotationDocument(
                lines=[
                    LineAnnotation(
                        id="L9",
                        vertices=((105.8410, 32.4310), (105.8480, 32.4380)),
                        show_length=True,
                    )
                ]
            ),
        ),
    )
    canvas = ExportPreviewCanvas()
    canvas.resize(480, 360)
    canvas.set_sheet(result.image, "", result.facts)
    canvas.overlay_annotation_lines(
        [
            LineAnnotation(
                id="L9",
                vertices=((105.8410, 32.4310), (105.8480, 32.4380)),
                show_length=True,
            )
        ]
    )
    assert canvas.annotation_line("L9") is not None
    assert canvas.annotation_line("L9").show_length is True


def test_fetch_context_reports_cache_progress(monkeypatch, tmp_path) -> None:
    """周边要素命中缓存时，进度要写明用了缓存，而不是一直停在获取中。"""
    from fx.features.map.infrastructure.map_context import overpass as module
    from fx.features.map.infrastructure.map_context.model import ContextBundle

    cached = ContextBundle(features=(), bounds=(105.8, 32.4, 105.9, 32.5), attribution="cache")
    monkeypatch.setattr(module, "_cache_path", lambda _bounds: tmp_path / "hit.json")
    monkeypatch.setattr(module, "_read_cache", lambda _path: cached)
    monkeypatch.setattr(module, "_cache_includes_routes", lambda _path: True)
    seen: list[str] = []
    bundle = module.fetch_context((105.84, 32.43, 105.85, 32.44), on_progress=seen.append)
    assert bundle is cached
    assert seen == ["周边要素已用本地缓存，共 0 个。"]


def test_render_reports_drawing_progress(qapp) -> None:  # noqa: ARG001
    """绘制预览时要报出当前步骤，避免长时间只显示一句正在绘制。"""
    seen: list[str] = []
    render_map_image(
        _document(),
        None,
        ExportOptions(width=400, height=300, basemap=None, bake_overlay=True, show_scale_bar=False),
        on_progress=seen.append,
    )
    assert "正在画线路、河流和地名…" in seen


def test_viewport_letterbox_keeps_selection_aspect(qapp) -> None:  # noqa: ARG001
    """框选是扁长条时，线路区上下留白，不把框外的地扩进来。"""
    frame = sheet_frame(800, 600)
    viewport = (0.0, 0.0, 1000.0, 200.0)
    view = _build_view(viewport, ExportOptions(width=800, height=600, basemap=None, viewport=viewport), frame)
    rect = viewport_pixel_rect(view, viewport)
    assert rect.width() <= frame.content_width + 1
    assert rect.height() < frame.content_height - 8


def test_note_box_width_reflows_text(qapp) -> None:  # noqa: ARG001
    """说明框拉开后按新宽度折行。"""
    narrow = _note_layout("工程简要说明", "一二三四五六七八九十" * 4, "Microsoft YaHei", 960, box_width=120)
    wide = _note_layout("工程简要说明", "一二三四五六七八九十" * 4, "Microsoft YaHei", 960, box_width=360)
    assert narrow[4] >= 120
    assert wide[4] >= 360
    assert len(narrow[2]) > len(wide[2])


def test_overlapping_place_names_are_separated(qapp) -> None:  # noqa: ARG001
    """两个地名挨在一起时，名字错开或收起，不再叠成一团。"""
    facts = SheetFacts(
        width=400,
        height=300,
        content=(20.0, 20.0, 360.0, 200.0),
        view=SheetView(0.0, 0.0, 1.0, 200.0, 150.0),
        lines=(),
        places=(
            SheetPlace("ring", 80.0, 80.0, "通江大坪", level="town"),
            SheetPlace("ring", 88.0, 82.0, "项目部驻地", level="village"),
        ),
    )
    laid = layout_sheet_labels(facts, "Microsoft YaHei")
    visible = [place for place in laid.places if not place.hide_name]
    assert visible
    if len(visible) == 2:
        first, second = visible
        assert first.name_at != second.name_at


def test_line_name_yields_to_place_name(qapp) -> None:  # noqa: ARG001
    """地名和路名仍压在一起时，收起路名。"""
    from fx.features.map.infrastructure.map_export.sheet_edit import SheetPolyline

    facts = SheetFacts(
        width=400,
        height=300,
        content=(20.0, 20.0, 360.0, 200.0),
        view=SheetView(0.0, 0.0, 1.0, 200.0, 150.0),
        lines=(
            SheetPolyline(
                "track",
                ((70.0, 80.0), (140.0, 80.0)),
                label="白鹤街",
                label_at=(120.0, 80.0),
            ),
        ),
        places=(SheetPlace("star", 80.0, 80.0, "苍溪县", level="city"),),
    )
    laid = layout_sheet_labels(facts, "Microsoft YaHei")
    visible_places = [place.name for place in laid.places if not place.hide_name]
    visible_lines = [line.label for line in laid.lines if line.label and not line.hide_label]
    assert "苍溪县" in visible_places
    assert "白鹤街" not in visible_lines


def test_tower_base_rings_are_not_labeled() -> None:
    """奥维塔基是闭合环，名字不能铺满施工图。"""
    assert _is_main_line_name("塔基_0") is False
    assert _is_main_line_name("塔基_12") is False
    assert _is_main_line_name("N159-N160") is True


def test_clip_polyline_to_quad_keeps_inside_diamond() -> None:
    """斜框只留下四边形里面的线段。"""
    diamond = ((5.0, 0.0), (10.0, 5.0), (5.0, 10.0), (0.0, 5.0))
    pieces = clip_polyline_to_quad([(5.0, -2.0), (5.0, 12.0)], diamond)
    assert len(pieces) == 1
    assert pieces[0][0][1] == 0.0
    assert pieces[0][-1][1] == 10.0
    outside = clip_polyline_to_quad([(-2.0, 0.0), (-1.0, 0.0)], diamond)
    assert outside == []


def test_rotated_viewport_quad_clips_outside_aabb_corners(qapp) -> None:  # noqa: ARG001
    """走廊放平后按屏幕四角裁，外接盒角落里的线不进图。"""
    from fx.features.map.infrastructure.ovital.projection import WebMercatorProjector, mercator_to_lonlat

    projector = WebMercatorProjector(SourceCrs.WGS84)
    center = projector.project_one(105.8450, 32.4350)
    # 屏幕正框放平后，世界坐标里是斜的。外接盒四个角在斜框外面。
    quad = (
        (center[0] - 200.0, center[1] + 800.0),
        (center[0] + 800.0, center[1] + 200.0),
        (center[0] + 200.0, center[1] - 800.0),
        (center[0] - 800.0, center[1] - 200.0),
    )
    xs = [point[0] for point in quad]
    ys = [point[1] for point in quad]
    aabb = (min(xs), min(ys), max(xs), max(ys))
    inside_lons, inside_lats = mercator_to_lonlat([center[0]], [center[1]])
    corner_lons, corner_lats = mercator_to_lonlat([aabb[0] + 30.0], [aabb[3] - 30.0])
    inside_lonlat = (float(inside_lons[0]), float(inside_lats[0]))
    corner_lonlat = (float(corner_lons[0]), float(corner_lats[0]))
    document = MapDocument(
        name="demo",
        source_format="ovkml",
        coordinate_note="测试",
        source_crs=SourceCrs.WGS84,
        features=(
            MapFeature(
                id="line/in",
                name="框内",
                folder="路径",
                parts=(
                    MapPart(
                        GeometryKind.LINE,
                        (inside_lonlat, (inside_lonlat[0] + 0.0002, inside_lonlat[1] + 0.0002)),
                    ),
                ),
            ),
            MapFeature(
                id="line/corner",
                name="外接盒角落",
                folder="路径",
                parts=(
                    MapPart(
                        GeometryKind.LINE,
                        (corner_lonlat, (corner_lonlat[0] + 0.0001, corner_lonlat[1])),
                    ),
                ),
            ),
        ),
    )
    result = render_map_image(
        document,
        None,
        ExportOptions(
            width=640,
            height=480,
            basemap=None,
            bake_overlay=False,
            show_scale_bar=False,
            viewport=aabb,
            viewport_quad=quad,
            map_rotation=0.6,
        ),
    )
    assert result.facts is not None
    sources = {line.source_id for line in result.facts.lines}
    assert "line/in" in sources
    assert "line/corner" not in sources


def test_unnamed_places_are_skipped(qapp) -> None:  # noqa: ARG001
    """没有名字的地名不再画空心圆。"""
    from fx.features.map.infrastructure.map_context.model import ContextBundle, ContextFeature

    context = ContextBundle(
        features=(
            ContextFeature(
                id="node/empty",
                category=ContextCategory.VILLAGE,
                parts=(MapPart(GeometryKind.POINT, ((105.8450, 32.4350),)),),
                name="",
                place="village",
            ),
            ContextFeature(
                id="node/city",
                category=ContextCategory.TOWN,
                parts=(MapPart(GeometryKind.POINT, ((105.8460, 32.4360),)),),
                name="广元",
                place="city",
            ),
        ),
        bounds=(105.84, 32.43, 105.85, 32.44),
    )
    result = render_map_image(
        _document(),
        context,
        ExportOptions(width=640, height=480, basemap=None, bake_overlay=False, show_scale_bar=False),
    )
    assert result.facts is not None
    names = {place.name for place in result.facts.places}
    assert "广元" in names
    assert "" not in names


def test_preview_pin_shows_label_and_can_hide_lengths(qapp) -> None:  # noqa: ARG001
    """预览里设施要写出名称；长度总开关关掉后手绘线不再占长度文字的位置。"""
    from fx.features.map.infrastructure.map_annotations.model import PinAnnotation

    result = render_map_image(
        _document(),
        None,
        ExportOptions(width=640, height=480, basemap=None, bake_overlay=False, show_scale_bar=False),
    )
    canvas = ExportPreviewCanvas()
    canvas.resize(480, 360)
    canvas.set_sheet(result.image, "", result.facts)
    canvas.overlay_annotation_pins(
        [PinAnnotation(id="p1", lon=105.8450, lat=32.4350, symbol_key="team", label="施工班组")]
    )
    markers = [item for item in canvas._user_markers]  # noqa: SLF001
    assert markers
    assert markers[0]._label == "施工班组"  # noqa: SLF001
    assert markers[0]._show_label is True  # noqa: SLF001
    canvas.overlay_annotation_lines(
        [
            LineAnnotation(
                id="L9",
                vertices=((105.8410, 32.4310), (105.8480, 32.4380)),
                show_length=True,
            )
        ]
    )
    canvas.set_show_annotation_lengths(False)
    line_item = canvas._annotation_lines[0]  # noqa: SLF001
    assert line_item._master_show_length is False  # noqa: SLF001
    assert line_item._label_rect() is None  # noqa: SLF001


def test_preview_annotation_line_is_clipped_to_sheet_content(qapp) -> None:  # noqa: ARG001
    """预览里的手绘线只留在线路区内，框外那一截不能整条叠上去。"""
    result = render_map_image(
        _document(),
        None,
        ExportOptions(width=640, height=480, basemap=None, bake_overlay=False, show_scale_bar=False),
    )
    assert result.facts is not None
    canvas = ExportPreviewCanvas()
    canvas.resize(480, 360)
    canvas.set_sheet(result.image, "", result.facts)
    canvas.overlay_annotation_lines(
        [
            LineAnnotation(
                id="L-out",
                vertices=((105.8200, 32.4200), (105.8450, 32.4350), (105.8700, 32.4500)),
                show_length=True,
            )
        ]
    )
    assert canvas._annotation_lines  # noqa: SLF001
    left, top, width, height = result.facts.content
    right = left + width
    bottom = top + height
    for item in canvas._annotation_lines:  # noqa: SLF001
        for point in item._points:  # noqa: SLF001
            assert left - 0.6 <= point.x() <= right + 0.6
            assert top - 0.6 <= point.y() <= bottom + 0.6


def test_surrounding_query_uses_quad_corners_not_aabb() -> None:
    """走廊放平后，周边查询按斜框四角取经纬度范围，不用外接盒。"""
    from fx.features.map.infrastructure.map_export import ExportOptions
    from fx.features.map.infrastructure.ovital.projection import mercator_to_lonlat
    from fx.features.map.presentation.workers.map_export_worker import surrounding_query_bounds

    quad = (
        (100.0, 180.0),
        (180.0, 100.0),
        (100.0, 20.0),
        (20.0, 100.0),
    )
    aabb = (20.0, 20.0, 180.0, 180.0)
    document = _document()
    quad_bounds = surrounding_query_bounds(
        document,
        ExportOptions(viewport=aabb, viewport_quad=quad),
    )
    aabb_bounds = surrounding_query_bounds(document, ExportOptions(viewport=aabb))
    assert quad_bounds is not None and aabb_bounds is not None
    quad_lons, quad_lats = mercator_to_lonlat([point[0] for point in quad], [point[1] for point in quad])
    assert quad_bounds[0] <= float(min(quad_lons))
    assert quad_bounds[2] >= float(max(quad_lons))
    aabb_area = (aabb_bounds[2] - aabb_bounds[0]) * (aabb_bounds[3] - aabb_bounds[1])
    quad_area = (quad_bounds[2] - quad_bounds[0]) * (quad_bounds[3] - quad_bounds[1])
    assert quad_area < aabb_area


def test_inner_viewport_reuses_cached_surroundings() -> None:
    """新框还落在上次取过的范围里时，周边要素可以沿用。"""
    from fx.features.map.presentation.workers.map_export_worker import query_bounds_cover

    cached = (105.80, 32.40, 105.90, 32.50)
    inner = (105.83, 32.42, 105.86, 32.46)
    outer = (105.79, 32.40, 105.90, 32.50)
    assert query_bounds_cover(cached, inner) is True
    assert query_bounds_cover(cached, outer) is False
    assert query_bounds_cover(None, inner) is False


def test_old_empty_name_prefs_use_construction_defaults(qapp) -> None:  # noqa: ARG001
    """旧偏好没写过名称隐藏键时，打开地图仍按施工图关掉塔号和村庄名。"""
    from fx.features.map.infrastructure.map_export.name_visibility import KEY_TOWERS, place_name_key
    from fx.features.map.presentation.export_prefs import MapExportPreviewPrefs, save_map_export_preview_prefs
    from fx.features.map.presentation.sheet_session import MapSheetSession

    save_map_export_preview_prefs(MapExportPreviewPrefs(hidden_name_keys=(), show_labels=True))
    session = MapSheetSession("prefs-migrate", load_prefs=True)
    assert KEY_TOWERS in session.hidden_name_keys
    assert place_name_key("village") in session.hidden_name_keys
    session.deleteLater()
