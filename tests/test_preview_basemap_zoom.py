"""出图预览放大后，底图要改用更高一级的瓦片，不能只把旧图拉大。"""

from __future__ import annotations

import math

from PySide6.QtCore import QPointF
from PySide6.QtGui import QColor, QImage, QPainter, QPixmap

from fx.features.map.domain.sheet_edit import SheetFacts, SheetPolyline, SheetView
from fx.features.map.drawing.tile_sources import TIANDITU_VECTOR
from fx.features.map.presentation.widgets.sheet_preview_canvas import ExportPreviewCanvas


def _facts() -> SheetFacts:
    """一张 800×600 的预览，线路区画在中间。"""
    return SheetFacts(
        width=800,
        height=600,
        content=(40.0, 40.0, 720.0, 480.0),
        view=SheetView(
            center_x=11_780_000.0,
            center_y=3_650_000.0,
            scale=0.08,
            origin_x=400.0,
            origin_y=280.0,
        ),
        lines=(),
        places=(),
    )


def test_preview_zoom_requests_higher_tile_level(qapp) -> None:
    """放大超过出图时的瓦片级别后，预览要请求更清晰的一级。"""
    canvas = ExportPreviewCanvas()
    canvas.resize(800, 600)
    image = QImage(800, 600, QImage.Format.Format_RGB32)
    image.fill(QColor("#f7f4ee"))
    canvas.set_sheet(image, "", _facts())
    canvas.set_basemap(TIANDITU_VECTOR, None, baked_zoom=12, allow_network=False)
    canvas.fit_to_window()
    fitted = canvas.live_basemap_zoom()
    canvas.zoom_by(4)
    zoomed = canvas.live_basemap_zoom()
    assert zoomed > fitted
    assert zoomed > 12
    assert canvas.live_basemap_active()
    keys = canvas.visible_live_tiles()
    assert keys
    assert all(zoom == zoomed for zoom, _tx, _ty in keys)
    facts = canvas.sheet_facts()
    assert facts is not None
    mapped = canvas.mercator_to_viewport().map(QPointF(facts.view.center_x, facts.view.center_y))
    expect_x = canvas._origin.x() + facts.view.origin_x * canvas._scale  # noqa: SLF001
    expect_y = canvas._origin.y() + facts.view.origin_y * canvas._scale  # noqa: SLF001
    assert abs(mapped.x() - expect_x) < 0.5
    assert abs(mapped.y() - expect_y) < 0.5
    canvas.close()


def test_preview_zoom_keeps_road_labels_screen_sized(qapp) -> None:
    """放大预览后，路名仍保持原来的屏幕字号，不跟着图面一起变大。"""
    facts = SheetFacts(
        width=800,
        height=600,
        content=(40.0, 80.0, 720.0, 400.0),
        view=SheetView(11_780_000.0, 3_650_000.0, 0.08, 400.0, 280.0),
        lines=(
            SheetPolyline(
                "national",
                ((180.0, 260.0), (620.0, 260.0)),
                label="G347",
                label_at=(220.0, 260.0),
            ),
        ),
        places=(),
    )
    canvas = ExportPreviewCanvas()
    canvas.resize(800, 600)
    image = QImage(800, 600, QImage.Format.Format_RGB32)
    image.fill(QColor("#f7f4ee"))
    canvas.set_sheet(image, "", facts)
    canvas.fit_to_window()
    label = canvas._line_labels[0]  # noqa: SLF001
    fitted = canvas.mapFromScene(label.sceneBoundingRect()).boundingRect().height()
    canvas.zoom_by(4)
    zoomed = canvas.mapFromScene(label.sceneBoundingRect()).boundingRect().height()
    assert fitted > 8
    assert abs(zoomed - fitted) <= 3
    canvas.close()


def _render(canvas: ExportPreviewCanvas) -> QImage:
    """把当前预览画到一张图上，便于核对瓦片落点。"""
    image = QImage(canvas.width(), canvas.height(), QImage.Format.Format_RGB32)
    image.fill(QColor("#ffffff"))
    painter = QPainter(image)
    canvas.render(painter)
    painter.end()
    return image


def _fill_visible_tiles(canvas: ExportPreviewCanvas) -> None:
    """用纯色块代替真实瓦片，落点对了线路区中心就会被盖住。"""
    layer = canvas.tile_layer()
    assert layer is not None
    tile = QPixmap(256, 256)
    tile.fill(QColor(220, 30, 30))
    for key in canvas.visible_live_tiles():
        layer._memory[key] = tile  # noqa: SLF001


def test_live_tiles_cover_the_map_and_stay_inside_content(qapp) -> None:
    """放大后的高清瓦片要盖住线路区，并且不能画到图名留白上。"""
    facts = SheetFacts(
        width=800,
        height=600,
        content=(40.0, 80.0, 720.0, 400.0),
        view=SheetView(
            center_x=11_780_000.0,
            center_y=3_650_000.0,
            scale=0.08,
            origin_x=400.0,
            origin_y=280.0,
            rotation=math.radians(32),
        ),
        lines=(),
        places=(),
    )
    canvas = ExportPreviewCanvas()
    canvas.resize(800, 600)
    image = QImage(800, 600, QImage.Format.Format_RGB32)
    image.fill(QColor("#f7f4ee"))
    canvas.set_sheet(image, "", facts)
    canvas.set_basemap(TIANDITU_VECTOR, None, baked_zoom=10, allow_network=False)
    canvas.fit_to_window()
    canvas.zoom_by(2)
    assert canvas.live_basemap_active()
    _fill_visible_tiles(canvas)
    painted = _render(canvas)
    scale = canvas._scale  # noqa: SLF001
    origin = canvas._origin  # noqa: SLF001
    center_x = int(origin.x() + facts.view.origin_x * scale)
    center_y = int(origin.y() + facts.view.origin_y * scale)
    margin_x = int(origin.x() + 400 * scale)
    margin_y = int(origin.y() + 24 * scale)
    center = painted.pixelColor(center_x, center_y)
    assert center.red() > 180 and center.green() < 80
    if 0 <= margin_x < painted.width() and 0 <= margin_y < painted.height():
        margin = painted.pixelColor(margin_x, margin_y)
        assert not (margin.red() > 180 and margin.green() < 80)
    canvas.close()
