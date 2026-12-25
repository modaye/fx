"""地图预览与导出修复的回归测试。

覆盖旁路标注隐藏、曲线加密、旋转框选、导出旋转、指北针位置、
分级过滤和符号库与图例同一套 key。
"""

from __future__ import annotations

import math

import pytest
from PySide6.QtCore import QPointF, QRectF
from PySide6.QtGui import QImage

from fx.features.map.infrastructure.map_annotations import (
    AnnotationDocument,
    LineAnnotation,
    PinAnnotation,
    merge_annotations_into_kml,
    read_annotations_from_kml,
)
from fx.features.map.infrastructure.map_annotations.curves import smooth_curve
from fx.features.map.infrastructure.map_annotations.sidecar import (
    is_annotation_sidecar,
    load_annotations_for_map,
    sidecar_file_name,
    visible_nodes,
    write_sidecar_annotations,
)
from fx.features.map.infrastructure.map_context.model import ContextBundle, ContextCategory, ContextFeature
from fx.features.map.infrastructure.map_export import ExportOptions, render_map_image
from fx.features.map.infrastructure.map_export.renderer import _View
from fx.features.map.infrastructure.map_export.sheet_edit import (
    LEGEND_CELLS,
    canonical_marker_kind,
    construction_visible_line_keys,
    construction_visible_place_keys,
    marker_icon_name,
)
from fx.features.map.infrastructure.ovital import read_ovital_bytes
from fx.features.map.infrastructure.ovital.model import GeometryKind, MapPart
from fx.features.map.infrastructure.ovital.projection import MapCamera
from fx.core.vfs.service import ROOT_NODE_ID, VirtualFsService
from fx.ui.tree_node_cache import TreeNodeCache

_KML = """<?xml version="1.0"?><kml xmlns="http://www.opengis.net/kml/2.2"><Document>
<Placemark><name>线</name><LineString><coordinates>
105.8300,32.4300,0 105.8650,32.4400,0 105.8810,32.4435,0
</coordinates></LineString></Placemark>
</Document></kml>""".encode()


def test_sidecar_stays_out_of_tree_browse_and_search(vfs: VirtualFsService) -> None:
    """旁路 KML 写进工作区，但目录树缓存看不到它。"""
    folder = vfs.create_folder(ROOT_NODE_ID, "总平面图")
    ovobj = vfs.create_file(folder.id, "阿坝施工7标.ovobj", b"OviO" + b"\x00" * 32)
    sidecar = write_sidecar_annotations(
        vfs,
        ovobj,
        AnnotationDocument(
            pins=[PinAnnotation(id="p1", symbol_key="office", lon=105.84, lat=32.43, label="项目部")]
        ),
    )

    assert is_annotation_sidecar(sidecar)
    assert sidecar.name == sidecar_file_name(ovobj.name)
    names = [node.name for node in visible_nodes(vfs.list_children(folder.id))]
    assert ovobj.name in names
    assert sidecar.name not in names

    cache = TreeNodeCache(vfs)
    assert sidecar.id not in cache.children_of(folder.id)
    restored = load_annotations_for_map(vfs, vfs.get(ovobj.id), b"")  # type: ignore[arg-type]
    assert len(restored.pins) == 1
    assert restored.pins[0].label == "项目部"


def test_clone_ovobj_does_not_share_original_sidecar(vfs: VirtualFsService) -> None:
    """复制没有旁路的 ovobj 时，不能把原文件的旁路挂到副本上。"""
    folder = vfs.create_folder(ROOT_NODE_ID, "地图")
    source = vfs.create_file(folder.id, "原图.ovobj", b"OviO" + b"\x00" * 16)
    write_sidecar_annotations(
        vfs,
        source,
        AnnotationDocument(
            pins=[PinAnnotation(id="p1", symbol_key="team", lon=105.85, lat=32.44, label="一班")]
        ),
    )
    cloned = vfs.clone_node_to_parent(source.id, folder.id, new_name="副本.ovobj")
    source_doc = load_annotations_for_map(vfs, vfs.get(source.id), b"")  # type: ignore[arg-type]
    cloned_doc = load_annotations_for_map(vfs, vfs.get(cloned.id), b"")  # type: ignore[arg-type]
    assert len(source_doc.pins) == 1
    assert len(cloned_doc.pins) == 1
    assert cloned_doc.pins[0].label == "一班"

    bare = vfs.create_file(folder.id, "空白.ovobj", b"OviO" + b"\x00" * 16)
    bare_clone = vfs.clone_node_to_parent(bare.id, folder.id, new_name="空白副本.ovobj")
    assert load_annotations_for_map(vfs, vfs.get(bare_clone.id), b"").is_empty  # type: ignore[union-attr]


def test_curve_densifies_but_keeps_endpoints() -> None:
    """曲线落库后点变多，首尾仍落在控制点上。"""
    controls = ((0.0, 0.0), (1.0, 1.0), (2.0, 0.0))
    smoothed = smooth_curve(controls)
    assert len(smoothed) > len(controls)
    assert smoothed[0] == controls[0]
    assert smoothed[-1] == controls[-1]


def test_curve_line_roundtrip_keeps_flag() -> None:
    """曲线标记要写进 KML 再读回来。"""
    raw = merge_annotations_into_kml(
        _KML,
        AnnotationDocument(
            lines=[
                LineAnnotation(
                    id="c1",
                    vertices=((105.83, 32.43), (105.85, 32.44), (105.87, 32.43)),
                    curve=True,
                )
            ]
        ),
    )
    restored = read_annotations_from_kml(raw)
    assert len(restored.lines) == 1
    assert restored.lines[0].curve is True


def test_rotated_box_uses_four_corners(qapp) -> None:
    """走廊放平后，框选范围要包住屏幕矩形的四个角。"""
    from fx.features.map.presentation.widgets.map_canvas import OvitalMapCanvas

    document = read_ovital_bytes(_KML, filename="t.ovkml")
    canvas = OvitalMapCanvas(basemap=False)
    canvas.resize(800, 600)
    canvas.set_document(document)
    canvas.fit_view()
    canvas.set_corridor_flat(True)
    from fx.features.map.infrastructure.map_annotations.symbols import SymbolLibrary

    controller = canvas.enable_annotations(SymbolLibrary())
    left, top, right, bottom = 120.0, 80.0, 360.0, 280.0
    corners = (
        canvas.screen_to_world(left, top),
        canvas.screen_to_world(right, top),
        canvas.screen_to_world(right, bottom),
        canvas.screen_to_world(left, bottom),
    )
    bounds = controller._world_bounds(QRectF(left, top, right - left, bottom - top))
    xs = [point[0] for point in corners]
    ys = [point[1] for point in corners]
    assert bounds[0] == pytest.approx(min(xs))
    assert bounds[1] == pytest.approx(min(ys))
    assert bounds[2] == pytest.approx(max(xs))
    assert bounds[3] == pytest.approx(max(ys))
    two_corner = (
        min(corners[0][0], corners[2][0]),
        min(corners[0][1], corners[2][1]),
        max(corners[0][0], corners[2][0]),
        max(corners[0][1], corners[2][1]),
    )
    if abs(canvas.map_rotation) > 1e-6:
        assert bounds != pytest.approx(two_corner)


def test_export_view_rotation_matches_camera() -> None:
    """导出视图的旋转公式要和画布相机一致。"""
    camera = MapCamera()
    camera.center_x = 10.0
    camera.center_y = 20.0
    camera.scale = 2.0
    camera.set_rotation(math.radians(30))
    view = _View(
        10.0,
        20.0,
        2.0,
        origin_x=400.0,
        origin_y=300.0,
        content_width=800,
        content_height=600,
        rotation=math.radians(30),
    )
    sx, sy = camera.world_to_screen(18.0, 27.0, 800.0, 600.0)
    pixel = view.to_pixel(18.0, 27.0)
    assert pixel.x() == pytest.approx(sx)
    assert pixel.y() == pytest.approx(sy)


def test_north_arrow_label_stays_clear_of_the_needle(qapp) -> None:
    """图幅指北针的 N 画在圆外，针尖附近保持箭头本身的颜色。"""
    from PySide6.QtCore import QPointF
    from PySide6.QtGui import QColor, QImage, QPainter

    from fx.features.map.drawing.annotation_painter import draw_north_arrow, north_arrow_padding

    size = 72.0
    pad = int(north_arrow_padding(size)) + 4
    image = QImage(int(size) + pad * 2, int(size) + pad * 2, QImage.Format.Format_ARGB32)
    image.fill(QColor("white"))
    painter = QPainter(image)
    painter.setRenderHint(QPainter.RenderHint.Antialiasing)
    center = QPointF(image.width() / 2, image.height() / 2)
    draw_north_arrow(painter, center, size_px=size, map_rotation_rad=0.0)
    painter.end()

    radius = size / 2
    tip_y = int(center.y() - radius * 0.70)
    tip = image.pixelColor(int(center.x()), tip_y)
    assert tip.red() > 140 and tip.green() < 90

    label_top = int(center.y() - radius - pad + 2)
    dark = 0
    for y in range(label_top, int(center.y() - radius)):
        for x in range(int(center.x() - 12), int(center.x() + 12)):
            color = image.pixelColor(x, y)
            if color.red() < 80 and color.green() < 80 and color.blue() < 80:
                dark += 1
    assert dark > 8


def test_legend_north_label_stays_clear_of_the_needle(qapp) -> None:
    """图例格子里的 N 也在圆外，不能压住缩小后的针尖。"""
    from PySide6.QtCore import QRectF
    from PySide6.QtGui import QColor, QImage, QPainter

    from fx.features.map.infrastructure.map_export.renderer import _paint_legend_symbol
    from fx.features.map.drawing.annotation_painter import legend_north_arrow_layout

    image = QImage(48, 48, QImage.Format.Format_ARGB32)
    image.fill(QColor("white"))
    painter = QPainter(image)
    painter.setRenderHint(QPainter.RenderHint.Antialiasing)
    cell = QRectF(4, 4, 36, 36)
    _paint_legend_symbol(painter, "north", "#C62828", cell)
    painter.end()

    center, size = legend_north_arrow_layout(cell)
    radius = size / 2

    reds: list[tuple[int, int]] = []
    darks: list[tuple[int, int]] = []
    for y in range(image.height()):
        for x in range(image.width()):
            color = image.pixelColor(x, y)
            if color.red() > 140 and color.green() < 90:
                reds.append((x, y))
            elif color.red() < 70 and color.green() < 70 and color.blue() < 70:
                darks.append((x, y))
    assert reds and darks
    assert min(y for _x, y in reds) < center.y() - radius * 0.45
    label = [(x, y) for x, y in darks if y < center.y() - radius]
    assert len(label) > 4
    touching = 0
    redset = set(reds)
    for x, y in label:
        if any((x + dx, y + dy) in redset for dx in range(-1, 2) for dy in range(-1, 2)):
            touching += 1
    assert touching == 0


def test_north_arrow_follows_map_rotation(qapp) -> None:
    """地图逆时针转 90 度后，真北改到屏幕左侧，针尖也跟着到左边。"""
    import math

    from PySide6.QtCore import QPointF
    from PySide6.QtGui import QColor, QImage, QPainter

    from fx.features.map.drawing.annotation_painter import draw_north_arrow

    size = 72.0
    image = QImage(120, 120, QImage.Format.Format_ARGB32)
    image.fill(QColor("white"))
    painter = QPainter(image)
    draw_north_arrow(painter, QPointF(60, 60), size_px=size, map_rotation_rad=math.pi / 2)
    painter.end()
    reds: list[tuple[int, int]] = []
    for y in range(image.height()):
        for x in range(image.width()):
            color = image.pixelColor(x, y)
            if color.red() > 140 and color.green() < 90:
                reds.append((x, y))
    assert reds
    cx = sum(x for x, _y in reds) / len(reds)
    cy = sum(y for _x, y in reds) / len(reds)
    assert cx < 56
    assert abs(cy - 60) < 6


def test_north_arrow_position_reaches_export(qapp) -> None:
    """预览里的指北针中心要写进导出图，不能每次回到右上角。"""
    document = read_ovital_bytes(_KML, filename="t.ovkml")
    common = dict(width=640, height=480, basemap=None, show_legend=True, bake_overlay=True)
    default = render_map_image(document, None, ExportOptions(**common))
    moved = render_map_image(
        document,
        None,
        ExportOptions(**common, north_arrow_pos=(0.20, 0.25)),
    )
    assert default.image != moved.image


def test_construction_filters_hide_small_roads_and_villages(qapp) -> None:
    """施工图默认不画县道、溪流和社区村庄。"""
    document = read_ovital_bytes(_KML, filename="t.ovkml")
    bundle = ContextBundle(
        features=(
            ContextFeature(
                id="way/county",
                category=ContextCategory.COUNTY,
                parts=(MapPart(GeometryKind.LINE, ((105.84, 32.43), (105.86, 32.44))),),
                name="X123",
            ),
            ContextFeature(
                id="node/village",
                category=ContextCategory.VILLAGE,
                parts=(MapPart(GeometryKind.POINT, ((105.85, 32.435),)),),
                name="上西坝",
                place="village",
            ),
            ContextFeature(
                id="node/town",
                category=ContextCategory.TOWN,
                parts=(MapPart(GeometryKind.POINT, ((105.845, 32.436),)),),
                name="昭化镇",
                place="town",
            ),
        ),
        bounds=(105.83, 32.42, 105.89, 32.45),
    )
    result = render_map_image(
        document,
        bundle,
        ExportOptions(
            width=640,
            height=480,
            basemap=None,
            bake_overlay=False,
            sheet_chrome=False,
            show_scale_bar=False,
            visible_line_keys=construction_visible_line_keys(),
            visible_place_keys=construction_visible_place_keys(),
        ),
    )
    assert result.facts is not None
    names = {place.name for place in result.facts.places}
    assert "上西坝" in names
    assert "昭化镇" in names
    assert "village" not in construction_visible_place_keys()
    assert "county" not in construction_visible_line_keys()
    baked = render_map_image(
        document,
        bundle,
        ExportOptions(
            width=640,
            height=480,
            basemap=None,
            bake_overlay=True,
            sheet_chrome=False,
            show_scale_bar=False,
            show_legend=False,
            visible_line_keys=construction_visible_line_keys(),
            visible_place_keys=construction_visible_place_keys(),
        ),
    )
    all_lines = render_map_image(
        document,
        bundle,
        ExportOptions(
            width=640,
            height=480,
            basemap=None,
            bake_overlay=True,
            sheet_chrome=False,
            show_scale_bar=False,
            show_legend=False,
        ),
    )
    assert baked.image != all_lines.image


def test_legend_and_library_share_marker_keys() -> None:
    """图例设施格与符号库使用同一套 key。"""
    kinds = {cell.kind for cell in LEGEND_CELLS if cell.role == "marker"}
    assert kinds == {"office", "material", "team"}
    assert canonical_marker_kind("forklift") == "material"
    assert canonical_marker_kind("house") == "team"
    assert marker_icon_name("material") == "forklift"
    assert marker_icon_name("team") == "house"


def test_preview_restores_remembered_north(qapp) -> None:
    """记下的指北针中心在换图后仍停在原处。"""
    from fx.features.map.presentation.export_prefs import MapExportPreviewPrefs
    from fx.features.map.presentation.widgets.sheet_preview_canvas import ExportPreviewCanvas

    canvas = ExportPreviewCanvas()
    canvas.resize(640, 480)
    image = QImage(640, 480, QImage.Format.Format_ARGB32)
    image.fill(0xFFFFFFFF)
    canvas.apply_prefs(MapExportPreviewPrefs(north_arrow_pos=(0.25, 0.30)))
    canvas.set_sheet(image, "", None)
    anchor = canvas.anchor("north")
    assert anchor is not None
    assert anchor[0] == pytest.approx(0.25, abs=0.02)
    assert anchor[1] == pytest.approx(0.30, abs=0.02)


def test_save_commits_unfinished_line(qapp) -> None:
    """保存前要把还没双击结束的折线收进文档。"""
    from fx.features.map.infrastructure.map_annotations.symbols import SymbolLibrary
    from fx.features.map.presentation.widgets.annotation_controller import InteractionMode
    from fx.features.map.presentation.widgets.map_canvas import OvitalMapCanvas

    document = read_ovital_bytes(_KML, filename="t.ovkml")
    canvas = OvitalMapCanvas(basemap=False)
    canvas.resize(800, 600)
    canvas.set_document(document)
    canvas.fit_view()
    controller = canvas.enable_annotations(SymbolLibrary())
    controller.set_mode(InteractionMode.DRAW_LINE)
    controller.handle_press(QPointF(200, 200))
    controller.handle_press(QPointF(280, 240))
    assert controller.document.lines == []
    assert controller.commit_pending_draft() is True
    assert len(controller.document.lines) == 1
