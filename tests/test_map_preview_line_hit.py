"""出图预览：线条只按线本身命中，外接矩形里的空白处仍可平移。

对应用户反馈：放大后拖动画布不跟手，曲线周围像有一块矩形挡住了拖动。
"""

from __future__ import annotations

from PySide6.QtCore import QPoint, QPointF, Qt
from PySide6.QtGui import QColor, QImage
from PySide6.QtTest import QTest

from fx.features.map.application.api import LineAnnotation
from fx.features.map.infrastructure.map_context.model import ContextBundle
from fx.features.map.infrastructure.map_export import ExportOptions, render_map_image
from fx.features.map.infrastructure.ovital import GeometryKind, MapDocument, MapFeature, MapPart, SourceCrs
from fx.features.map.presentation.widgets.sheet_preview_canvas import ExportPreviewCanvas
from fx.features.map.presentation.widgets.sheet_preview_items import AnnotationLineItem, FactLineItem


def _bent_document() -> MapDocument:
    """一条大弯折线，外接矩形会盖住线路区里的大块空白。"""
    return MapDocument(
        name="样本",
        source_format="ovkml",
        coordinate_note="测试",
        features=(
            MapFeature(
                id="line",
                name="弯曲线",
                folder="线路",
                parts=(
                    MapPart(
                        GeometryKind.LINE,
                        (
                            (105.8420, 32.4350),
                            (105.8480, 32.4480),
                            (105.8600, 32.4340),
                            (105.8720, 32.4470),
                        ),
                    ),
                ),
            ),
        ),
        source_crs=SourceCrs.WGS84,
    )


def _preview(qapp) -> ExportPreviewCanvas:
    result = render_map_image(
        _bent_document(),
        ContextBundle.empty(),
        ExportOptions(width=800, height=600, basemap=None, bake_overlay=False, show_scale_bar=False),
    )
    assert result.facts is not None
    canvas = ExportPreviewCanvas()
    canvas.resize(700, 560)
    canvas.set_sheet(result.image, "", result.facts)
    canvas.overlay_annotation_lines(
        [
            LineAnnotation(
                id="curve-1",
                vertices=((105.844, 32.436), (105.850, 32.446), (105.858, 32.435), (105.870, 32.445)),
                width_px=2.5,
                show_length=False,
                curve=True,
            )
        ]
    )
    canvas.show()
    QTest.qWaitForWindowExposed(canvas)
    qapp.processEvents()
    canvas.zoom_by(2.4)
    qapp.processEvents()
    return canvas


def _shape_contains(item: FactLineItem | AnnotationLineItem, scene: QPointF) -> bool:
    return item.shape().contains(item.mapFromScene(scene))


def _find_view_point(canvas: ExportPreviewCanvas, *, on_line: bool) -> QPoint:
    """在视口里找一个点：要么落在线上，要么落在线的外接矩形里但离线较远。"""
    assert canvas._fact_root is not None
    fact = next(item for item in canvas._fact_root.childItems() if isinstance(item, FactLineItem))
    annotation = canvas._annotation_lines[0]
    for y in range(16, canvas.viewport().height() - 16, 4):
        for x in range(16, canvas.viewport().width() - 16, 4):
            view = QPoint(x, y)
            scene = canvas.mapToScene(view)
            on_fact = _shape_contains(fact, scene)
            on_annotation = _shape_contains(annotation, scene)
            in_bbox = fact.sceneBoundingRect().contains(scene) or annotation.sceneBoundingRect().contains(scene)
            if on_line and (on_fact or on_annotation):
                return view
            if not on_line and in_bbox and not on_fact and not on_annotation:
                return view
    raise AssertionError("视口里找不到可用的测试点")


def _drag(canvas: ExportPreviewCanvas, start: QPoint, delta: QPoint) -> QPointF:
    before = canvas.mapToScene(canvas.viewport().rect().center())
    QTest.mousePress(canvas.viewport(), Qt.MouseButton.LeftButton, Qt.KeyboardModifier.NoModifier, start)
    QTest.mouseMove(canvas.viewport(), start + delta, 20)
    QTest.mouseRelease(
        canvas.viewport(),
        Qt.MouseButton.LeftButton,
        Qt.KeyboardModifier.NoModifier,
        start + delta,
    )
    QTest.qWait(20)
    after = canvas.mapToScene(canvas.viewport().rect().center())
    return after - before


def test_drag_inside_line_bounding_box_still_pans(qapp) -> None:
    """点在曲线外接矩形内部、但没有点到线本身时，左键拖动应平移画布。"""
    canvas = _preview(qapp)
    try:
        start = _find_view_point(canvas, on_line=False)
        moved = _drag(canvas, start, QPoint(0, 36))
        assert abs(moved.y()) > 8
        assert canvas.selected_annotation_line() is None
        assert not any(isinstance(item, FactLineItem) and item.isSelected() for item in canvas._scene.selectedItems())
    finally:
        canvas.close()


def test_click_on_line_selects_the_line(qapp) -> None:
    """点在线本身上仍可选中，便于 Delete 删除。"""
    canvas = _preview(qapp)
    try:
        start = _find_view_point(canvas, on_line=True)
        QTest.mouseClick(canvas.viewport(), Qt.MouseButton.LeftButton, Qt.KeyboardModifier.NoModifier, start)
        qapp.processEvents()
        selected = canvas._scene.selectedItems()
        assert any(isinstance(item, (FactLineItem, AnnotationLineItem)) for item in selected)
    finally:
        canvas.close()


def test_fit_keeps_sheet_centered_after_scene_padding(qapp) -> None:
    """扩大场景后，整图仍落在窗口中央。"""
    canvas = ExportPreviewCanvas()
    canvas.resize(640, 820)
    image = QImage(1600, 1000, QImage.Format.Format_RGB32)
    image.fill(QColor("#ddeedd"))
    canvas.set_image(image, "")
    canvas.show()
    QTest.qWaitForWindowExposed(canvas)
    qapp.processEvents()
    try:
        center = canvas.mapFromScene(QPointF(800, 500))
        assert abs(center.x() - canvas.width() / 2) < 3
        assert abs(center.y() - canvas.height() / 2) < 3
    finally:
        canvas.close()


def test_vertical_drag_moves_the_sheet_before_height_overflows(qapp) -> None:
    """图幅高度还没超出窗口时，上下拖也要带动画面，不能只剩左右拖。"""
    canvas = ExportPreviewCanvas()
    canvas.resize(640, 820)
    image = QImage(1600, 1000, QImage.Format.Format_RGB32)
    image.fill(QColor("#ddeedd"))
    canvas.set_image(image, "")
    canvas.show()
    QTest.qWaitForWindowExposed(canvas)
    qapp.processEvents()
    # 窗口实际高度随环境变化。放大到图幅仍矮于视口，再检查上下拖动。
    room = canvas.viewport().height() * 0.92
    target = room / canvas._image.height()
    if canvas._scale > 0:
        canvas.zoom_by(target / canvas._scale)
    qapp.processEvents()
    assert canvas._image.height() * canvas._scale < canvas.viewport().height()
    start = QPoint(canvas.viewport().width() // 2, canvas.viewport().height() // 2)
    before = canvas.mapToScene(start)
    QTest.mousePress(canvas.viewport(), Qt.MouseButton.LeftButton, Qt.KeyboardModifier.NoModifier, start)
    QTest.mouseMove(canvas.viewport(), start + QPoint(0, 50), 20)
    QTest.mouseRelease(
        canvas.viewport(),
        Qt.MouseButton.LeftButton,
        Qt.KeyboardModifier.NoModifier,
        start + QPoint(0, 50),
    )
    qapp.processEvents()
    after = canvas.mapToScene(start)
    try:
        assert abs(after.y() - before.y()) > 8
    finally:
        canvas.close()
