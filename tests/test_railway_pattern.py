"""铁路在预览和出图里画成黑白相间的线条，不再用枕木短横。"""

from __future__ import annotations

from PySide6.QtCore import QPointF
from PySide6.QtGui import QColor, QImage, QPainter, QPainterPath

from fx.features.map.drawing.map_renderer import paint_railway_pattern
from fx.features.map.infrastructure.map_context.model import ContextBundle, ContextCategory, ContextFeature
from fx.features.map.infrastructure.map_export import ExportOptions, render_map_image
from fx.features.map.infrastructure.ovital import GeometryKind, MapDocument, MapFeature, MapPart, SourceCrs
from fx.features.map.presentation.widgets.sheet_preview_canvas import ExportPreviewCanvas
from fx.features.map.presentation.widgets.sheet_preview_items import FactLineItem


def _blank(width: int = 240, height: int = 80) -> QImage:
    image = QImage(width, height, QImage.Format.Format_RGB32)
    image.fill(QColor("#ddeedd"))
    return image


def _dark(color: QColor) -> bool:
    return color.red() < 40 and color.green() < 40 and color.blue() < 40


def _light(color: QColor) -> bool:
    return color.red() > 200 and color.green() > 200 and color.blue() > 200


def _best_along(image: QImage, x: int, y: int) -> QColor:
    """取采样点上的线心颜色。正中是纸面时，再看旁边一格有没有落到线上。"""
    if 0 <= x < image.width() and 0 <= y < image.height():
        center = image.pixelColor(x, y)
        if _dark(center) or _light(center):
            return center
    for dy in range(-2, 3):
        for dx in range(-2, 3):
            px, py = x + dx, y + dy
            if not (0 <= px < image.width() and 0 <= py < image.height()):
                continue
            color = image.pixelColor(px, py)
            if _dark(color) or _light(color):
                return color
    return image.pixelColor(max(0, min(image.width() - 1, x)), max(0, min(image.height() - 1, y)))


def _sample_centerline(image: QImage, y: int, x0: int, x1: int) -> tuple[int, int]:
    dark = 0
    light = 0
    for x in range(x0, x1):
        color = image.pixelColor(x, y)
        if _dark(color):
            dark += 1
        elif _light(color):
            light += 1
    return dark, light


def test_railway_pattern_alternates_black_and_white(qapp) -> None:  # noqa: ARG001
    """一条水平铁路应同时留下黑段和白段，线外不再伸出枕木。"""
    image = _blank()
    painter = QPainter(image)
    paint_railway_pattern(painter, ((20.0, 40.0), (220.0, 40.0)), 4.0)
    painter.end()

    dark, light = _sample_centerline(image, 40, 30, 210)
    assert dark > 20
    assert light > 20
    above = image.pixelColor(80, 28)
    below = image.pixelColor(80, 52)
    assert not _dark(above)
    assert not _dark(below)


def test_preview_railway_uses_black_white_pattern(qapp) -> None:  # noqa: ARG001
    """出图预览里的铁路对象按黑白图样绘制。"""
    path = QPainterPath(QPointF(16.0, 30.0))
    path.lineTo(200.0, 30.0)
    item = FactLineItem("railway", path, "#424242", 2.0, railway=True)
    image = _blank(220, 60)
    painter = QPainter(image)
    item.paint(painter, None)
    painter.end()

    dark, light = _sample_centerline(image, 30, 24, 190)
    assert dark > 16
    assert light > 16


def test_exported_railway_is_black_white_not_sleepers(qapp) -> None:  # noqa: ARG001
    """成品图上的铁路也是黑白线段，沿线能扫到黑像素和白像素。"""
    document = MapDocument(
        name="铁路",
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
    bundle = ContextBundle(
        features=(
            ContextFeature(
                id="way/rail",
                category=ContextCategory.RAILWAY,
                parts=(MapPart(GeometryKind.LINE, ((105.8410, 32.4350), (105.8490, 32.4350))),),
                name="广达线",
            ),
        ),
        bounds=(105.83, 32.42, 105.86, 32.45),
    )
    result = render_map_image(
        document,
        bundle,
        ExportOptions(
            width=640,
            height=480,
            basemap=None,
            bake_overlay=True,
            show_scale_bar=False,
            show_legend=False,
            visible_line_keys=("route", "railway"),
        ),
    )
    assert result.facts is not None
    rail = next(line for line in result.facts.lines if line.key == "railway")
    image = result.image.convertToFormat(QImage.Format.Format_RGB32)
    dark = 0
    light = 0
    for start, end in zip(rail.points, rail.points[1:]):
        steps = max(8, int(((end[0] - start[0]) ** 2 + (end[1] - start[1]) ** 2) ** 0.5))
        for index in range(steps):
            t = index / steps
            x = int(round(start[0] + (end[0] - start[0]) * t))
            y = int(round(start[1] + (end[1] - start[1]) * t))
            if not (0 <= x < image.width() and 0 <= y < image.height()):
                continue
            color = _best_along(image, x, y)
            if _dark(color):
                dark += 1
            elif _light(color):
                light += 1
    assert dark > 8
    assert light > 8


def test_preview_canvas_shows_railway_pattern(qapp) -> None:
    """预览画布铺上事实后，铁路仍按黑白图样出现。"""
    document = MapDocument(
        name="铁路",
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
    bundle = ContextBundle(
        features=(
            ContextFeature(
                id="way/rail",
                category=ContextCategory.RAILWAY,
                parts=(MapPart(GeometryKind.LINE, ((105.8410, 32.4350), (105.8490, 32.4350))),),
                name="广达线",
            ),
        ),
        bounds=(105.83, 32.42, 105.86, 32.45),
    )
    result = render_map_image(
        document,
        bundle,
        ExportOptions(width=640, height=480, basemap=None, bake_overlay=False, show_scale_bar=False),
    )
    canvas = ExportPreviewCanvas()
    canvas.resize(640, 480)
    canvas.set_sheet(result.image, "", result.facts)
    rail = next(
        item
        for item in canvas._fact_root.childItems()
        if isinstance(item, FactLineItem) and item.style_key == "railway"
    )
    image = QImage(640, 480, QImage.Format.Format_RGB32)
    image.fill(QColor("#ffffff"))
    painter = QPainter(image)
    rail.paint(painter, None)
    painter.end()
    path = rail.path()
    dark = 0
    light = 0
    length = path.length()
    for distance in range(8, int(length) - 8, 2):
        point = path.pointAtPercent(path.percentAtLength(float(distance)))
        color = image.pixelColor(int(round(point.x())), int(round(point.y())))
        if _dark(color):
            dark += 1
        elif _light(color):
            light += 1
    canvas.close()
    assert dark > 4
    assert light > 4
