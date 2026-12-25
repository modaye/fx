"""奥维地图画布的绘制性能与抽稀行为。

这些用例锁住两件事：一是大量顶点下不能退回 ``QPainterPath`` 描边（会慢一个数量级），
二是交互期间必须走低画质路径。阈值按宽松倍数设定，避免不同机器上偶发抖动。
"""

from __future__ import annotations

import math
import time

import pytest
from PySide6.QtCore import QPoint, QPointF
from PySide6.QtGui import QColor, QImage

from fx.features.map.infrastructure.ovital import (
    FeatureStyle,
    GeometryKind,
    MapDocument,
    MapFeature,
    MapPart,
)
from fx.features.map.presentation.widgets.map_canvas import OvitalMapCanvas


def _dense_document(count: int = 60_000) -> MapDocument:
    """一条密到每像素几十个点的闭合环，模拟真实省界/水库。"""
    vertices = []
    for index in range(count):
        angle = index / count * 2 * math.pi
        vertices.append((105.0 + 0.4 * math.cos(angle), 31.0 + 0.3 * math.sin(angle)))
    vertices.append(vertices[0])
    feature = MapFeature(
        id="dense",
        name="密集面",
        folder="测试",
        parts=(MapPart(GeometryKind.RING, tuple(vertices)),),
    )
    point = MapFeature(
        id="dot",
        name="点",
        folder="测试",
        parts=(MapPart(GeometryKind.POINT, ((105.0, 31.0),)),),
    )
    return MapDocument(name="性能样本", source_format="ovkml", coordinate_note="测试", features=(feature, point))


@pytest.fixture
def canvas(qapp) -> OvitalMapCanvas:  # noqa: ARG001
    widget = OvitalMapCanvas(basemap=False)
    widget.resize(1200, 800)
    widget.set_document(_dense_document())
    widget.fit_view()
    return widget


def test_static_repaint_reuses_pixmap(canvas: OvitalMapCanvas) -> None:
    """视野不变时重绘应直接贴图，不应重新描边。"""
    image = QImage(canvas.size(), QImage.Format.Format_ARGB32)
    canvas.render(image, QPoint())
    started = time.perf_counter()
    for _ in range(20):
        canvas.render(image, QPoint())
    static_ms = (time.perf_counter() - started) / 20 * 1000
    assert static_ms < 5.0, f"静止重绘 {static_ms:.1f}ms，位图缓存没生效"


def test_drag_frame_is_fast(canvas: OvitalMapCanvas) -> None:
    """拖动时每帧都要在全图重画，必须走低画质路径才跟得上鼠标。"""
    image = QImage(canvas.size(), QImage.Format.Format_ARGB32)
    canvas.render(image, QPoint())
    canvas._begin_interaction()  # noqa: SLF001
    started = time.perf_counter()
    frames = 10
    for index in range(frames):
        canvas._center_x += 1e-4 * index  # noqa: SLF001
        canvas._invalidate_cache()  # noqa: SLF001
        canvas.render(image, QPoint())
    per_frame = (time.perf_counter() - started) / frames * 1000
    assert per_frame < 40.0, f"拖动单帧 {per_frame:.1f}ms，低画质路径没生效"


def test_full_quality_frame_stays_interactive(canvas: OvitalMapCanvas) -> None:
    """高质量单帧也不应超过 60ms；超过就说明又回到了逐点描边。"""
    image = QImage(canvas.size(), QImage.Format.Format_ARGB32)
    canvas.render(image, QPoint())
    started = time.perf_counter()
    frames = 5
    for _ in range(frames):
        canvas._invalidate_cache()  # noqa: SLF001
        canvas.render(image, QPoint())
    per_frame = (time.perf_counter() - started) / frames * 1000
    assert per_frame < 60.0, f"高质量单帧 {per_frame:.1f}ms"


def test_decimation_drops_points_but_keeps_endpoints(canvas: OvitalMapCanvas) -> None:
    """抽稀后点数应显著减少，且闭合环仍然闭合。"""
    canvas.render(QImage(canvas.size(), QImage.Format.Format_ARGB32), QPoint())
    bucket, bucket_scale = canvas._bucket()  # noqa: SLF001
    item = canvas._by_id["dense"]  # noqa: SLF001
    poly = item.parts[0].polygon(bucket, bucket_scale)
    assert 3 <= poly.count() < 60_000
    assert poly.at(0) == poly.at(poly.count() - 1)


def test_decimation_is_cached_per_bucket(canvas: OvitalMapCanvas) -> None:
    """同一档位重复取折线应返回同一个对象，不能每次重建。"""
    bucket, bucket_scale = canvas._bucket()  # noqa: SLF001
    item = canvas._by_id["dense"]  # noqa: SLF001
    first = item.parts[0].polygon(bucket, bucket_scale)
    second = item.parts[0].polygon(bucket, bucket_scale)
    assert first is second


def test_cache_invalidated_when_view_changes(canvas: OvitalMapCanvas) -> None:
    """缩放后不能再贴旧位图。"""
    image = QImage(canvas.size(), QImage.Format.Format_ARGB32)
    canvas.render(image, QPoint())
    assert canvas._cache is not None  # noqa: SLF001
    canvas.zoom_by(2.0)
    assert canvas._cache is None  # noqa: SLF001


def test_labels_toggle_invalidates_cache(canvas: OvitalMapCanvas) -> None:
    image = QImage(canvas.size(), QImage.Format.Format_ARGB32)
    canvas.render(image, QPoint())
    canvas.set_labels_visible(False)
    assert canvas._cache is None  # noqa: SLF001


def test_point_marker_wins_over_line_through_it(qapp) -> None:  # noqa: ARG001
    """塔位点常压在线上。点选必须优先命中点，否则用户永远选不到塔位。"""
    line = MapFeature(
        id="line",
        name="回路",
        folder="测试",
        parts=(
            MapPart(
                GeometryKind.LINE,
                ((105.0, 31.0), (105.05, 31.05), (105.1, 31.0)),
            ),
        ),
    )
    middle = (105.05, 31.05)
    marker = MapFeature(
        id="tower",
        name="塔位",
        folder="测试",
        parts=(MapPart(GeometryKind.POINT, (middle,)),),
    )
    document = MapDocument(
        name="点选样本",
        source_format="ovkml",
        coordinate_note="测试",
        features=(line, marker),
    )
    canvas = OvitalMapCanvas(basemap=False)
    canvas.resize(800, 600)
    canvas.set_document(document)
    canvas.fit_view()

    world = canvas.project_lonlat(*middle)
    screen = canvas._world_to_screen(*world)  # noqa: SLF001
    assert canvas._pick(screen.x(), screen.y()) == "tower"  # noqa: SLF001


def test_focusing_single_point_does_not_overflow(qapp) -> None:  # noqa: ARG001
    """
    双击塔位点（单点地物）后必须还能正常绘制。

    单点地物的包围盒宽高都是 0。曾经用 ``1e-6`` 兜底，缩放被推到 6 亿倍，
    屏幕坐标达到 1e12，``int(screen.x())`` 在 ``paintEvent`` 里抛
    ``OverflowError``，连带把绘图设备销毁，窗口直接崩掉。
    """
    tower = MapFeature(
        id="tower",
        name="L回_04",
        folder="塔位",
        parts=(MapPart(GeometryKind.POINT, ((105.05, 31.05),)),),
    )
    # 另放一条远处的线，放大后才明显偏离中心，暴露坐标溢出。
    line = MapFeature(
        id="far-line",
        name="远处线路",
        folder="塔位",
        parts=(MapPart(GeometryKind.LINE, ((105.30, 31.30), (105.32, 31.32))),),
    )
    document = MapDocument(
        name="单点聚焦",
        source_format="ovkml",
        coordinate_note="测试",
        features=(tower, line),
    )
    canvas = OvitalMapCanvas(basemap=False)
    canvas.resize(800, 600)
    canvas.set_document(document)
    canvas.fit_view()
    fit_scale = canvas._scale  # noqa: SLF001

    canvas.focus_feature("tower")

    # 缩放必须留在合理范围：单点聚焦是「放大到街区级」，不是放大到原子级。
    assert canvas._scale < fit_scale * 10_000  # noqa: SLF001
    # 真正会崩的那一步：绘制一帧
    image = QImage(canvas.size(), QImage.Format.Format_ARGB32)
    canvas.render(image, QPoint())

    # 屏幕坐标必须是有限且有限的量级
    anchor = canvas._by_id["tower"].label_anchor
    screen = canvas._world_to_screen(anchor.x(), anchor.y())  # noqa: SLF001
    assert abs(screen.x()) < 1e7
    assert abs(screen.y()) < 1e7


def test_on_screen_rejects_huge_coordinates() -> None:
    """视口判定不能依赖 ``int()``：超大坐标要判为不可见而不是抛异常。"""
    from PySide6.QtCore import QRect

    from fx.features.map.presentation.widgets.map_canvas import _grid_index, _on_screen

    rect = QRect(0, 0, 800, 600)
    assert _on_screen(QPointF(400, 300), rect) is True
    assert _on_screen(QPointF(2_337_223_711_278, 300), rect) is False
    assert _on_screen(QPointF(float("inf"), 300), rect) is False
    assert _on_screen(QPointF(float("nan"), 300), rect) is False

    # 格子序号同样不能溢出
    assert abs(_grid_index(1.99e11, 64)) < 10**7


def test_file_style_overrides_folder_colour(qapp) -> None:  # noqa: ARG001
    """文件里声明了 LineStyle 就用它，同一条走廊才画得出奥维里的多种颜色。"""
    styled = MapFeature(
        id="styled",
        name="带样式",
        folder="测试",
        parts=(MapPart(GeometryKind.LINE, ((105.0, 31.0), (105.1, 31.05))),),
        style=FeatureStyle(color="#00ffff", opacity=0.5, width=3.0),
    )
    plain = MapFeature(
        id="plain",
        name="无样式",
        folder="测试",
        parts=(MapPart(GeometryKind.LINE, ((105.0, 31.1), (105.1, 31.15))),),
    )
    document = MapDocument(
        name="样式样本",
        source_format="ovkml",
        coordinate_note="测试",
        features=(styled, plain),
    )
    canvas = OvitalMapCanvas(basemap=False)
    canvas.resize(800, 600)
    canvas.set_document(document)

    styled_item = canvas._by_id["styled"]  # noqa: SLF001
    plain_item = canvas._by_id["plain"]  # noqa: SLF001
    assert styled_item.color.name() == "#00ffff"
    assert styled_item.color.alphaF() == pytest.approx(0.5, abs=0.01)
    assert styled_item.line_width == pytest.approx(3.0)
    # 没有样式的地物仍按文件夹配色，并且线宽回到默认值。
    assert plain_item.color.name() == canvas.color_for_folder("测试").name()
    assert plain_item.line_width == pytest.approx(1.4)


def _ink_pixels(canvas: OvitalMapCanvas) -> int:
    """和底色不同的像素数。点位圆点和文字都会算进去。"""
    image = QImage(canvas.size(), QImage.Format.Format_RGB32)
    canvas.render(image, QPoint())
    background = QColor("#F7F9FB").rgb()
    count = 0
    for y in range(image.height()):
        for x in range(image.width()):
            if image.pixel(x, y) != background:
                count += 1
    return count


def test_label_and_point_switches_are_independent(qapp) -> None:  # noqa: ARG001
    """关掉塔号后圆点仍在；关掉塔位后圆点消失。拖动时圆点跟着塔位开关走。"""
    points = MapFeature(
        id="dots",
        name="塔位甲",
        folder="塔位",
        parts=(MapPart(GeometryKind.POINT, ((105.0, 31.0), (105.02, 31.01))),),
    )
    document = MapDocument(name="点", source_format="ovkml", coordinate_note="", features=(points,))
    canvas = OvitalMapCanvas(basemap=False)
    canvas.resize(400, 300)
    canvas.set_document(document)

    shown = _ink_pixels(canvas)
    canvas.set_labels_visible(False)
    labels_hidden = _ink_pixels(canvas)
    assert shown > labels_hidden
    assert labels_hidden > 0

    canvas.set_points_visible(False)
    assert _ink_pixels(canvas) == 0

    canvas.set_points_visible(True)
    canvas._interacting = True  # noqa: SLF001
    canvas._invalidate_cache()  # noqa: SLF001
    assert _ink_pixels(canvas) > 0
    canvas.set_points_visible(False)
    canvas._invalidate_cache()  # noqa: SLF001
    assert _ink_pixels(canvas) == 0
