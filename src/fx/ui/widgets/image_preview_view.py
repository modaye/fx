"""图片预览画布：``QGraphicsView`` 里放一张图，拖动平移，滚轮围绕光标缩放。

图片像素本身就是上到下的，和屏幕一致，这里不再做 Y 轴翻转。
缩放只改视图的比例；平移改滚动条。``mapToScene`` 会忽略变换矩阵里的平移，
所以不能靠 ``translate`` 拖动。另存时仍然用原始字节，不改像素。
"""

from __future__ import annotations

from PySide6.QtCore import QPoint, QPointF, Qt, Signal
from PySide6.QtGui import QBrush, QColor, QImage, QMouseEvent, QPainter, QPen, QPixmap, QWheelEvent
from PySide6.QtWidgets import (
    QGraphicsPixmapItem,
    QGraphicsRectItem,
    QGraphicsScene,
    QGraphicsView,
)

#: 滚轮一格在 Qt 里的 ``angleDelta``。触控板的小步进会按这个值折算成不足一格。
_WHEEL_NOTCH = 120.0

#: 每格滚轮的缩放倍数。放大是它，缩小是它的倒数。
_ZOOM_STEP = 1.15

#: 相对原始像素的缩放下限和上限。1.0 表示一个图片像素对应一个屏幕像素。
_MIN_SCALE = 0.05
_MAX_SCALE = 32.0

#: 透明区域棋盘格的单元边长（图片像素）。放大后格子跟着变大，能看出那一块是透明的。
_CHECKER_CELL = 8

#: 场景比图片四周各扩这么多倍，缩小之后仍然拖得动，不会被滚动范围夹死。
_PAN_MARGIN_FACTOR = 4

#: 图外面的底色。和棋盘格分开，避免把白边看成透明。
_MARGIN_COLOR = QColor("#E6E6E6")

#: 还没载入、或载入失败时，画在画布中央的说明文字颜色。
_NOTE_COLOR = QColor("#757575")


def image_from_rgba(width: int, height: int, rgba: bytes) -> QImage:
    """
    把紧排的 RGBA 字节画成 ``QImage``。

    长度必须是 ``width * height * 4``。返回的图拥有自己的缓冲，调用方可以丢掉原始字节。
    """
    expected = width * height * 4
    if width <= 0 or height <= 0 or len(rgba) != expected:
        return QImage()
    image = QImage(width, height, QImage.Format.Format_RGBA8888)
    if image.isNull():
        return QImage()
    stride = image.bytesPerLine()
    pointer = image.bits()
    if hasattr(pointer, "setsize"):
        pointer.setsize(image.sizeInBytes())
    target = memoryview(pointer).cast("B")
    row_bytes = width * 4
    if stride == row_bytes:
        target[:expected] = rgba
    else:
        for y in range(height):
            start = y * stride
            src = y * row_bytes
            target[start : start + row_bytes] = rgba[src : src + row_bytes]
    return image


def _checker_pixmap() -> QPixmap:
    """2×2 棋盘格，刷到图下面表示透明。"""
    cell = _CHECKER_CELL
    image = QImage(cell * 2, cell * 2, QImage.Format.Format_RGB32)
    light = QColor("#FFFFFF")
    dark = QColor("#D5D5D5")
    for y in range(image.height()):
        for x in range(image.width()):
            use_dark = ((x // cell) + (y // cell)) % 2 == 1
            image.setPixelColor(x, y, dark if use_dark else light)
    return QPixmap.fromImage(image)


class ImagePreviewView(QGraphicsView):
    """
    单张图片的查看器。

    左键拖动时画面跟着走；滚轮以光标下的像素为锚点缩放。
    「适合窗口」在视图尺寸变化时保持适配，一旦用户拖动或缩放过就不再自动重排。
    """

    zoom_changed = Signal(float)
    """当前缩放系数（1 表示实际像素大小）。"""

    def __init__(self, parent=None) -> None:
        super().__init__(parent)
        self._scene = QGraphicsScene(self)
        self.setScene(self._scene)
        self._plate = QGraphicsRectItem()
        self._plate.setPen(QPen(Qt.PenStyle.NoPen))
        self._plate.setBrush(QBrush(_checker_pixmap()))
        self._plate.setZValue(0)
        self._photo = QGraphicsPixmapItem()
        self._photo.setTransformationMode(Qt.TransformationMode.SmoothTransformation)
        self._photo.setZValue(1)
        self._scene.addItem(self._plate)
        self._scene.addItem(self._photo)

        self._has_image = False
        self._user_adjusted = False
        self._panning = False
        self._last_pos = QPointF()
        self._note = ""
        self._last_viewport_size = self.viewport().size()

        self.setFrameShape(QGraphicsView.Shape.NoFrame)
        self.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.setVerticalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.setTransformationAnchor(QGraphicsView.ViewportAnchor.NoAnchor)
        self.setResizeAnchor(QGraphicsView.ViewportAnchor.NoAnchor)
        # 默认的居中对齐会在图比窗口小时把画面拽回去，拖动和锚点缩放都会失效。
        # 位置只放在视图变换里，对齐固定在左上角。
        self.setAlignment(Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignTop)
        self.setDragMode(QGraphicsView.DragMode.NoDrag)
        self.setBackgroundBrush(_MARGIN_COLOR)
        self.setFocusPolicy(Qt.FocusPolicy.WheelFocus)
        self.setMouseTracking(False)
        self.viewport().setCursor(Qt.CursorShape.OpenHandCursor)

    def has_image(self) -> bool:
        """是否已经有一张可显示的图。"""
        return self._has_image

    def scale_factor(self) -> float:
        """当前缩放。没有旋转时就是变换矩阵的 ``m11``。"""
        return float(self.transform().m11())

    def displayed_image(self) -> QImage:
        """画面上的原图像素。没有图时返回空图。"""
        return self._photo.pixmap().toImage()

    def set_image(self, image: QImage) -> None:
        """换上新图并缩放到适合当前窗口。空图等同于清空。"""
        if image.isNull() or image.width() <= 0 or image.height() <= 0:
            self.clear()
            return
        self._photo.setPixmap(QPixmap.fromImage(image))
        rect = self._photo.boundingRect()
        self._plate.setRect(rect)
        pad = max(rect.width(), rect.height(), 1.0) * _PAN_MARGIN_FACTOR
        self._scene.setSceneRect(rect.adjusted(-pad, -pad, pad, pad))
        self._has_image = True
        self._note = ""
        self.fit_view()

    def clear(self) -> None:
        """去掉当前图和说明文字。"""
        self._photo.setPixmap(QPixmap())
        self._plate.setRect(0, 0, 0, 0)
        self._scene.setSceneRect(0, 0, 0, 0)
        self._has_image = False
        self._user_adjusted = False
        self._note = ""
        self._stop_panning()
        self.resetTransform()
        self.viewport().update()

    def set_placeholder(self, text: str) -> None:
        """清掉图，在画布中央写一句说明（例如打不开的原因）。"""
        self.clear()
        self._note = text
        self.viewport().update()

    def fit_view(self) -> None:
        """整张图放进当前窗口，多出来的边留白。之后窗口变了还会继续适配。"""
        if not self._has_image:
            return
        self._user_adjusted = False
        self.resetTransform()
        if self._photo.boundingRect().isEmpty() or self.viewport().width() < 2 or self.viewport().height() < 2:
            self.zoom_changed.emit(self.scale_factor())
            return
        self.fitInView(self._photo, Qt.AspectRatioMode.KeepAspectRatio)
        self.zoom_changed.emit(self.scale_factor())

    def actual_size(self) -> None:
        """一个图片像素对应一个屏幕像素，并把图移到视口中央。"""
        if not self._has_image:
            return
        self._user_adjusted = True
        self.resetTransform()
        self._center_image()
        self.zoom_changed.emit(self.scale_factor())

    def zoom_in(self) -> None:
        """以视口中心放大一档。"""
        self.zoom_by(_ZOOM_STEP)

    def zoom_out(self) -> None:
        """以视口中心缩小一档。"""
        self.zoom_by(1.0 / _ZOOM_STEP)

    def zoom_by(self, factor: float) -> None:
        """以视口中心缩放。``factor`` > 1 放大。"""
        center = self.viewport().rect().center()
        self.zoom_at(QPointF(center), factor)

    def zoom_at(self, view_pos: QPointF, factor: float) -> None:
        """
        以视口坐标 ``view_pos`` 为锚点缩放。

        锚点下的图片位置保持不动。结果会被夹在最小和最大缩放之间。
        """
        if not self._has_image or factor <= 0:
            return
        current = self.scale_factor()
        if current <= 0:
            return
        target = min(_MAX_SCALE, max(_MIN_SCALE, current * factor))
        applied = target / current
        if abs(applied - 1.0) < 1e-4:
            return
        self._user_adjusted = True
        anchor = QPoint(int(round(view_pos.x())), int(round(view_pos.y())))
        scene_before = self.mapToScene(anchor)
        self.scale(applied, applied)
        new_scale = self.scale_factor()
        # mapToScene 只认比例和滚动条：scene = (view + scroll) / scale。
        self.horizontalScrollBar().setValue(int(round(scene_before.x() * new_scale - anchor.x())))
        self.verticalScrollBar().setValue(int(round(scene_before.y() * new_scale - anchor.y())))
        self.zoom_changed.emit(new_scale)

    def pan_by(self, delta_x: float, delta_y: float) -> None:
        """按屏幕像素平移，画面跟着拖动方向走。"""
        if not self._has_image or (delta_x == 0 and delta_y == 0):
            return
        self._user_adjusted = True
        self.horizontalScrollBar().setValue(self.horizontalScrollBar().value() - int(round(delta_x)))
        self.verticalScrollBar().setValue(self.verticalScrollBar().value() - int(round(delta_y)))

    def wheelEvent(self, event: QWheelEvent) -> None:  # noqa: N802
        if not self._has_image:
            event.ignore()
            return
        delta = event.angleDelta().y()
        if delta == 0:
            delta = event.pixelDelta().y()
        if delta == 0:
            event.ignore()
            return
        steps = delta / _WHEEL_NOTCH
        self.zoom_at(event.position(), _ZOOM_STEP**steps)
        event.accept()

    def mousePressEvent(self, event: QMouseEvent) -> None:  # noqa: N802
        if event.button() == Qt.MouseButton.LeftButton and self._has_image:
            self._panning = True
            self._last_pos = event.position()
            self.viewport().setCursor(Qt.CursorShape.ClosedHandCursor)
            self.viewport().grabMouse()
            self.setFocus(Qt.FocusReason.MouseFocusReason)
            event.accept()
            return
        super().mousePressEvent(event)

    def mouseMoveEvent(self, event: QMouseEvent) -> None:  # noqa: N802
        if self._panning:
            pos = event.position()
            delta = pos - self._last_pos
            self._last_pos = pos
            self.pan_by(delta.x(), delta.y())
            event.accept()
            return
        super().mouseMoveEvent(event)

    def mouseReleaseEvent(self, event: QMouseEvent) -> None:  # noqa: N802
        if event.button() == Qt.MouseButton.LeftButton and self._panning:
            self._stop_panning()
            event.accept()
            return
        super().mouseReleaseEvent(event)

    def resizeEvent(self, event) -> None:  # noqa: N802
        super().resizeEvent(event)
        size = self.viewport().size()
        if size == self._last_viewport_size:
            return
        self._last_viewport_size = size
        if self._has_image and not self._user_adjusted:
            self.fit_view()

    def showEvent(self, event) -> None:  # noqa: N802
        super().showEvent(event)
        if self._has_image and not self._user_adjusted:
            self.fit_view()

    def hideEvent(self, event) -> None:  # noqa: N802
        self._stop_panning()
        super().hideEvent(event)

    def paintEvent(self, event) -> None:  # noqa: N802
        super().paintEvent(event)
        if self._has_image or not self._note:
            return
        painter = QPainter(self.viewport())
        try:
            painter.setPen(_NOTE_COLOR)
            painter.drawText(
                self.viewport().rect(),
                Qt.AlignmentFlag.AlignCenter | Qt.TextFlag.TextWordWrap,
                self._note,
            )
        finally:
            painter.end()

    def _center_image(self) -> None:
        """在当前缩放下把图心移到视口中心。不改变「用户已调整」标记。"""
        if self._has_image:
            self.centerOn(self._photo)

    def _stop_panning(self) -> None:
        if not self._panning:
            return
        self._panning = False
        self.viewport().setCursor(Qt.CursorShape.OpenHandCursor)
        if self.viewport().mouseGrabber() is self.viewport():
            self.viewport().releaseMouse()


__all__ = ["ImagePreviewView", "image_from_rgba"]
