"""奥维地图画布的绘制性能与抽稀行为。

这些用例锁住两件事：一是大量顶点下不能退回 ``QPainterPath`` 描边（会慢一个数量级），
二是交互期间必须走低画质路径。阈值按宽松倍数设定，避免不同机器上偶发抖动。
"""

from __future__ import annotations

import math
import time

import pytest
from PySide6.QtCore import QPoint
from PySide6.QtGui import QImage

from fx.services.ovital import GeometryKind, MapDocument, MapFeature, MapPart
from fx.ui.widgets.ovital_map_canvas import OvitalMapCanvas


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
    widget = OvitalMapCanvas()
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
