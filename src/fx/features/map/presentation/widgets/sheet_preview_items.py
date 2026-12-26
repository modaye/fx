"""预览图面上的矢量对象。

线路和地名的位置是事实，不接收拖动，但可选中后按 Delete 从本张图删掉。
设施图标和自由文字是用户摆的，可以拖、可以删。
手绘折线跟标注走，预览里保持可选、可改样式、可关长度。
"""

from __future__ import annotations

import math
from dataclasses import replace

from PySide6.QtCore import QPointF, QRectF, Qt
from PySide6.QtGui import (
    QColor,
    QFont,
    QFontMetrics,
    QImage,
    QPainter,
    QPainterPath,
    QPainterPathStroker,
    QPen,
    QPixmap,
)
from PySide6.QtWidgets import QGraphicsItem, QGraphicsPathItem, QGraphicsTextItem, QStyleOptionGraphicsItem, QWidget

from fx.features.map.application.api import format_distance_m, path_length_m
from fx.features.map.application.api import LineAnnotation
from fx.features.map.presentation.drawing import (
    MARKER_SIZE,
    PLACE_SIZE,
    TextStyle,
    marker_icon_name,
)
from fx.features.map.drawing.annotation_painter import _paint_length_label, icon_geometry, length_label_rect

_FONT = "Microsoft YaHei"
_LABEL = QColor("#1a1a1a")
_HALO = QColor(255, 255, 255, 230)


class FactClipItem(QGraphicsItem):
    """线路区域的裁剪框。线画到留白里会被切掉，和导出图一致。"""

    def __init__(self, rect: QRectF) -> None:
        super().__init__()
        self._rect = rect
        self.setFlag(QGraphicsItem.GraphicsItemFlag.ItemClipsChildrenToShape, True)
        self.setAcceptedMouseButtons(Qt.MouseButton.NoButton)
        self.setZValue(0.4)

    def set_rect(self, rect: QRectF) -> None:
        """换一张图时改裁剪范围。"""
        self.prepareGeometryChange()
        self._rect = rect
        self.update()

    def boundingRect(self) -> QRectF:  # noqa: N802
        return self._rect

    def paint(self, _painter: QPainter, _option: QStyleOptionGraphicsItem, _widget: QWidget | None = None) -> None:  # noqa: N802
        """本身不画东西，只负责把子对象裁在线路区域内。"""


class FactLineItem(QGraphicsPathItem):
    """一条事实线路。不能拖，可选中后 Delete 删除；颜色和线宽由图例样式决定。"""

    def __init__(
        self,
        key: str,
        path: QPainterPath,
        color: str,
        width: float,
        *,
        dashed: bool = False,
        feature_id: str = "",
        railway: bool = False,
    ) -> None:
        super().__init__(path)
        self.style_key = key
        self.feature_id = feature_id
        self._railway = railway
        self._rail_color = QColor(color)
        self._rail_width = max(width, 0.6)
        pen = QPen(QColor(color), max(width, 0.6))
        pen.setCapStyle(Qt.PenCapStyle.RoundCap)
        pen.setJoinStyle(Qt.PenJoinStyle.RoundJoin)
        if dashed:
            pen.setStyle(Qt.PenStyle.DashLine)
            pen.setDashPattern([4.0, 3.0])
        self.setPen(pen)
        self.setBrush(Qt.BrushStyle.NoBrush)
        self.setFlag(QGraphicsItem.GraphicsItemFlag.ItemIsSelectable, True)
        self.setAcceptedMouseButtons(Qt.MouseButton.LeftButton)
        self.setCursor(Qt.CursorShape.ArrowCursor)
        self.setToolTip(
            "线路位置来自文件或地图数据，不能拖动。"
            "单击选中后按 Delete 可从图上删掉；双击图例里对应的线条可改颜色和线宽。"
        )

    def _pick_width(self) -> float:
        """点选宽度略宽于笔画，但仍只包住线本身。"""
        return max(8.0, self.pen().widthF() + 4.0)

    def boundingRect(self) -> QRectF:  # noqa: N802
        extra = self._pick_width()
        return self.path().boundingRect().adjusted(-extra, -extra, extra, extra)

    def shape(self) -> QPainterPath:  # noqa: N802
        """命中区域是沿线描边，不是外接矩形。"""
        stroker = QPainterPathStroker()
        stroker.setWidth(self._pick_width())
        stroker.setCapStyle(Qt.PenCapStyle.RoundCap)
        stroker.setJoinStyle(Qt.PenJoinStyle.RoundJoin)
        return stroker.createStroke(self.path())

    def paint(self, painter: QPainter, option: QStyleOptionGraphicsItem, widget: QWidget | None = None) -> None:  # noqa: N802
        """按线本身绘制。选中时沿笔画加亮，不画外接矩形。"""
        del option, widget
        painter.setPen(self.pen())
        painter.setBrush(Qt.BrushStyle.NoBrush)
        painter.drawPath(self.path())
        if self._railway:
            path = self.path()
            painter.save()
            painter.setPen(QPen(self._rail_color, max(0.8, self._rail_width * 0.7)))
            spacing = 9.0
            tick = max(3.0, self._rail_width * 2.2)
            length = path.length()
            distance = spacing
            while distance < length:
                point = path.pointAtPercent(path.percentAtLength(distance))
                angle = path.angleAtPercent(path.percentAtLength(distance))
                radians = math.radians(angle)
                dx = math.sin(radians) * tick
                dy = math.cos(radians) * tick
                painter.drawLine(QPointF(point.x() - dx, point.y() - dy), QPointF(point.x() + dx, point.y() + dy))
                distance += spacing
            painter.restore()
        if self.isSelected():
            painter.setPen(QPen(QColor("#1565C0"), max(1.2, self.pen().widthF() + 1.6), Qt.PenStyle.DashLine))
            painter.setBrush(Qt.BrushStyle.NoBrush)
            painter.drawPath(self.path())


_LINE_LABEL_GAP = 6.0
"""线路名称默认贴在锚点左侧时，文字右缘与线之间的空隙。"""


class FactLabelItem(QGraphicsItem):
    """线路名称。默认在线左侧，可以拖开；选中后 Delete 删除。"""

    def __init__(
        self,
        style_key: str,
        text: str,
        font_family: str = _FONT,
        *,
        feature_id: str = "",
        source_id: str = "",
    ) -> None:
        super().__init__()
        self.style_key = style_key
        self.feature_id = feature_id
        self.source_id = source_id
        self._text = text
        self._user_moved = False
        self._view_scale = 1.0
        self._anchor: QPointF | None = None
        self._content_left: float | None = None
        self._font = QFont(font_family)
        self._font.setPixelSize(14)
        self._font.setBold(False)
        metrics = QFontMetrics(self._font)
        self._width = metrics.horizontalAdvance(text)
        self._height = metrics.height()
        self.setFlags(
            QGraphicsItem.GraphicsItemFlag.ItemIsMovable
            | QGraphicsItem.GraphicsItemFlag.ItemIsSelectable
            | QGraphicsItem.GraphicsItemFlag.ItemSendsGeometryChanges
        )
        self.setCursor(Qt.CursorShape.SizeAllCursor)
        self.setZValue(5)
        self.setToolTip(
            "按住 Alt 再拖可挪开。默认在线路左侧；普通拖动是平移画布。"
            "选中后按 Delete 可删掉这段名称。"
        )

    @property
    def text(self) -> str:
        """图上显示的名称。"""
        return self._text

    @property
    def user_moved(self) -> bool:
        """用户是否拖过。没拖过的仍跟默认左侧走。"""
        return self._user_moved

    @property
    def text_width(self) -> float:
        """文字宽度，摆默认位置时用。"""
        return float(self._width)

    @property
    def text_height(self) -> float:
        """文字高度。"""
        return float(self._height)

    def set_view_scale(self, view_scale: float) -> None:
        """画布放大时把字缩回屏幕大小。线路位置不动，名字不再跟着图一起变大。"""
        self.prepareGeometryChange()
        self._view_scale = max(float(view_scale), 1e-6)
        self.setScale(1.0 / self._view_scale)
        if not self._user_moved and self._anchor is not None:
            self.place_left_of(self._anchor, self._content_left)

    def place_left_of(self, anchor: QPointF, content_left: float | None = None) -> None:
        """
        放到线路左端附近，不算用户拖动。

        优先写在锚点左侧；若会超出线路区域左边界，则贴在边界内侧，
        避免被裁剪框切掉。宽度按当前屏幕比例折回图面，放大后名字仍贴在线旁。
        """
        self._user_moved = False
        self._anchor = QPointF(anchor)
        self._content_left = content_left
        width = self._width / self._view_scale
        gap = _LINE_LABEL_GAP / self._view_scale
        x = anchor.x() - width - gap
        if content_left is not None:
            x = max(float(content_left) + 2.0 / self._view_scale, x)
        self.setPos(QPointF(x, anchor.y() - self._height * 0.35 / self._view_scale))

    def mark_user_moved(self) -> None:
        """拖动结束后记成用户摆过。"""
        self._user_moved = True

    def set_user_pos(self, pos: QPointF) -> None:
        """恢复用户拖过的位置。"""
        self._user_moved = True
        self.setPos(pos)

    def boundingRect(self) -> QRectF:  # noqa: N802
        return QRectF(0, 0, self._width + 4, self._height + 4)

    def paint(self, painter: QPainter, _option: QStyleOptionGraphicsItem, _widget: QWidget | None = None) -> None:  # noqa: N802
        painter.setFont(self._font)
        origin = QPointF(0, QFontMetrics(self._font).ascent())
        painter.setPen(_HALO)
        for dx, dy in ((-1, 0), (1, 0), (0, -1), (0, 1)):
            painter.drawText(origin + QPointF(dx, dy), self._text)
        painter.setPen(_LABEL)
        painter.drawText(origin, self._text)
        if self.isSelected():
            painter.setPen(QPen(QColor("#2a6faf"), 1.0, Qt.PenStyle.DashLine))
            painter.setBrush(Qt.BrushStyle.NoBrush)
            painter.drawRect(self.boundingRect())


class PlaceMarkItem(QGraphicsItem):
    """市县或乡镇。位置是事实，符号和图例一致；可选中后 Delete 删除。"""

    def __init__(
        self,
        kind: str,
        name: str,
        font_family: str = _FONT,
        image_path: str = "",
        *,
        feature_id: str = "",
        level: str = "",
    ) -> None:
        super().__init__()
        self.kind = kind
        self.feature_id = feature_id
        self.level = level
        self._name = name
        self._show_name = True
        self._layout_hidden = False
        self._name_at: QPointF | None = None
        self._view_scale = 1.0
        self._pixmap = QPixmap()
        self.set_image(image_path)
        self._font = QFont(font_family)
        self._font.setPixelSize(13)
        metrics = QFontMetrics(self._font)
        self._text_width = metrics.horizontalAdvance(name) if name else 0.0
        self._text_height = metrics.height()
        self.setFlag(QGraphicsItem.GraphicsItemFlag.ItemIsSelectable, True)
        self.setAcceptedMouseButtons(Qt.MouseButton.LeftButton)
        self.setCursor(Qt.CursorShape.ArrowCursor)
        if kind == "star":
            self.setToolTip("市、县。位置来自地图数据，不能拖动。选中后 Delete 删除；双击图例可换图标。")
        else:
            self.setToolTip("乡镇、地名。位置来自地图数据，不能拖动。选中后 Delete 删除；双击图例可换图标。")

    def set_image(self, path: str) -> None:
        """换成自定义图标。空路径或读失败时恢复内置符号。"""
        self._pixmap = _pixmap_from_path(path)
        self.update()

    def set_view_scale(self, view_scale: float) -> None:
        """符号和地名保持屏幕大小。放大预览时不再盖住底下的路。"""
        self.prepareGeometryChange()
        self._view_scale = max(float(view_scale), 1e-6)
        self.setTransformOriginPoint(0.0, 0.0)
        self.setScale(1.0 / self._view_scale)

    def set_name_visible(self, visible: bool) -> None:
        """只改名字画不画。地名符号还在。"""
        if self._show_name == visible:
            return
        self.prepareGeometryChange()
        self._show_name = visible
        self.update()

    def set_layout_hidden(self, hidden: bool) -> None:
        """避让后收起名字。用户再打开写名时仍保持收起，避免重新叠在一起。"""
        self._layout_hidden = hidden
        self.update()

    def set_name_at(self, origin: QPointF | None) -> None:
        """名字相对本符号的位置。``None`` 表示仍贴在右侧。"""
        self.prepareGeometryChange()
        self._name_at = origin
        self.update()

    def boundingRect(self) -> QRectF:  # noqa: N802
        half = PLACE_SIZE / 2 + 2
        show_name = self._show_name and not self._layout_hidden
        extra = self._text_width + 16 if show_name and self._name else 8
        rect = QRectF(-half, -half, PLACE_SIZE + extra, max(PLACE_SIZE, self._text_height) + 4)
        if show_name and self._name and self._name_at is not None:
            text = QRectF(
                self._name_at.x(),
                self._name_at.y() - self._text_height,
                self._text_width + 4,
                self._text_height + 4,
            )
            rect = rect.united(text)
        return rect

    def paint(self, painter: QPainter, _option: QStyleOptionGraphicsItem, _widget: QWidget | None = None) -> None:  # noqa: N802
        rect = QRectF(-PLACE_SIZE / 2, -PLACE_SIZE / 2, PLACE_SIZE, PLACE_SIZE)
        if not self._pixmap.isNull():
            _draw_pixmap(painter, rect, self._pixmap)
            text_color = QColor("#222222")
        elif self.kind == "star":
            color = QColor("#d23b3b")
            for path, fill, outlined in icon_geometry("star", rect, color):
                painter.setPen(QPen(fill.darker(150), 0.8) if outlined else Qt.PenStyle.NoPen)
                painter.setBrush(fill)
                painter.drawPath(path)
            text_color = color
        else:
            painter.setPen(QPen(QColor("#222222"), 1.6))
            painter.setBrush(Qt.BrushStyle.NoBrush)
            painter.drawEllipse(rect.adjusted(2, 2, -2, -2))
            text_color = QColor("#222222")
        if not self._show_name or self._layout_hidden or not self._name:
            return
        painter.setFont(self._font)
        origin = (
            self._name_at
            if self._name_at is not None
            else QPointF(PLACE_SIZE / 2 + 4, self._text_height * 0.15)
        )
        painter.setPen(_HALO)
        for dx, dy in ((-1, 0), (1, 0), (0, -1), (0, 1)):
            painter.drawText(origin + QPointF(dx, dy), self._name)
        painter.setPen(text_color)
        painter.drawText(origin, self._name)
        if self.isSelected():
            painter.setPen(QPen(QColor("#2a6faf"), 1.0, Qt.PenStyle.DashLine))
            painter.setBrush(Qt.BrushStyle.NoBrush)
            painter.drawRect(self.boundingRect())


class UserMarkerItem(QGraphicsItem):
    """用户从图例拖上图的设施。可以拖动，Delete 删除。"""

    def __init__(self, kind: str, color: str, image_path: str = "", annotation_id: str = "") -> None:
        super().__init__()
        self.kind = kind
        self.annotation_id = annotation_id
        self._color = QColor(color)
        self._pixmap = QPixmap()
        self._label = ""
        self._show_label = False
        self._pin_show_label = True
        #: 图标边长。图例里改过尺寸时按符号库里的值走，默认沿用基准大小。
        self._size = MARKER_SIZE
        self.set_image(image_path)
        self.setFlags(
            QGraphicsItem.GraphicsItemFlag.ItemIsMovable
            | QGraphicsItem.GraphicsItemFlag.ItemIsSelectable
            | QGraphicsItem.GraphicsItemFlag.ItemSendsGeometryChanges
        )
        self.setCursor(Qt.CursorShape.SizeAllCursor)
        self.setZValue(6)
        self.setToolTip("这是你摆上的设施，可以拖动，按 Delete 删除。不会改动线路位置。")

    def set_image(self, path: str) -> None:
        """换成自定义图标。空路径或读失败时恢复内置符号。"""
        self._pixmap = _pixmap_from_path(path)
        self.update()

    def set_symbol_size(self, size_px: float) -> None:
        """改图标边长。图例里调过尺寸后，已摆上的图标按新大小重画。"""
        size = max(12.0, float(size_px))
        if abs(size - self._size) < 0.01:
            return
        self.prepareGeometryChange()
        self._size = size
        self.update()

    def set_label(self, text: str, visible: bool, *, pin_show_label: bool | None = None) -> None:
        """设施名称。关掉写名后只留图标。"""
        self.prepareGeometryChange()
        self._label = text
        if pin_show_label is not None:
            self._pin_show_label = bool(pin_show_label)
        self._show_label = bool(visible) and bool(text)
        self.update()

    @property
    def pin_show_label(self) -> bool:
        """图钉自己是否允许写名。名称树总开关另算。"""
        return self._pin_show_label

    def boundingRect(self) -> QRectF:  # noqa: N802
        half = self._size / 2
        rect = QRectF(-half, -half, self._size, self._size)
        if self._show_label and self._label:
            metrics = QFontMetrics(QFont(_FONT))
            width = float(metrics.horizontalAdvance(self._label))
            rect = rect.united(
                QRectF(-width / 2, half + 2, width, float(metrics.height()) + 2)
            )
        return rect

    def paint(self, painter: QPainter, _option: QStyleOptionGraphicsItem, _widget: QWidget | None = None) -> None:  # noqa: N802
        half = self._size / 2
        rect = QRectF(-half, -half, self._size, self._size).adjusted(1, 1, -1, -1)
        if not self._pixmap.isNull():
            _draw_pixmap(painter, rect, self._pixmap)
        else:
            for path, fill, outlined in icon_geometry(marker_icon_name(self.kind), rect, self._color):
                if outlined:
                    painter.setPen(QPen(fill.darker(150), max(rect.width() * 0.045, 0.6)))
                else:
                    painter.setPen(Qt.PenStyle.NoPen)
                painter.setBrush(fill)
                painter.drawPath(path)
        if self._show_label and self._label:
            font = QFont(_FONT)
            font.setPixelSize(12)
            painter.setFont(font)
            metrics = QFontMetrics(font)
            width = metrics.horizontalAdvance(self._label)
            origin = QPointF(-width / 2.0, MARKER_SIZE / 2.0 + 2.0 + metrics.ascent())
            painter.setPen(_HALO)
            for dx, dy in ((-1, 0), (1, 0), (0, -1), (0, 1)):
                painter.drawText(origin + QPointF(dx, dy), self._label)
            painter.setPen(_LABEL)
            painter.drawText(origin, self._label)
        if self.isSelected():
            painter.setPen(QPen(QColor("#2a6faf"), 1.0, Qt.PenStyle.DashLine))
            painter.setBrush(Qt.BrushStyle.NoBrush)
            painter.drawRect(QRectF(-MARKER_SIZE / 2, -MARKER_SIZE / 2, MARKER_SIZE, MARKER_SIZE))


class AnnotationLineItem(QGraphicsItem):
    """预览图上的手绘折线。位置跟经纬度，样式和长度标注可以改。"""

    def __init__(
        self,
        line: LineAnnotation,
        points: tuple[QPointF, ...],
        *,
        show_length: bool = True,
    ) -> None:
        super().__init__()
        self._line = line
        self._points = points
        self._show_length_here = bool(show_length)
        self._master_show_length = True
        self.setFlag(QGraphicsItem.GraphicsItemFlag.ItemIsSelectable, True)
        self.setAcceptedMouseButtons(Qt.MouseButton.LeftButton)
        self.setCursor(Qt.CursorShape.ArrowCursor)
        self.setZValue(4.5)
        self.setToolTip("手绘线。选中后可用工具条「线条样式」改颜色和线宽，也可双击或右键。Delete 删除。")

    @property
    def annotation_id(self) -> str:
        """对应标注文档里的折线 id。"""
        return self._line.id

    @property
    def line(self) -> LineAnnotation:
        """当前这条折线的样式副本。"""
        return self._line

    def apply_line(self, line: LineAnnotation) -> None:
        """换成新的颜色、线宽或长度开关。顶点保持不变。"""
        self.prepareGeometryChange()
        self._line = line
        self.update()

    def set_show_length(self, visible: bool) -> None:
        """打开或关掉长度文字。"""
        if self._line.show_length == visible:
            return
        self.apply_line(replace(self._line, show_length=visible))

    def set_master_show_length(self, visible: bool) -> None:
        """总开关。关掉后即使这条线自己开着长度也不写。"""
        visible = bool(visible)
        if self._master_show_length == visible:
            return
        self.prepareGeometryChange()
        self._master_show_length = visible
        self.update()

    def boundingRect(self) -> QRectF:  # noqa: N802
        if not self._points:
            return QRectF()
        xs = [point.x() for point in self._points]
        ys = [point.y() for point in self._points]
        pad = max(8.0, self._line.width_px + 4.0)
        rect = QRectF(min(xs) - pad, min(ys) - pad, max(xs) - min(xs) + pad * 2, max(ys) - min(ys) + pad * 2)
        label = self._label_rect()
        if label is not None:
            rect = rect.united(label.adjusted(-2, -2, 2, 2))
        return rect

    def shape(self) -> QPainterPath:  # noqa: N802
        path = QPainterPath()
        if len(self._points) < 2:
            return path
        stroke = QPainterPath()
        stroke.moveTo(self._points[0])
        for point in self._points[1:]:
            stroke.lineTo(point)
        stroker = QPainterPathStroker()
        stroker.setWidth(max(10.0, self._line.width_px + 8.0))
        path = stroker.createStroke(stroke)
        label = self._label_rect()
        if label is not None:
            path.addRect(label)
        return path

    def paint(self, painter: QPainter, _option: QStyleOptionGraphicsItem, _widget: QWidget | None = None) -> None:  # noqa: N802
        if len(self._points) < 2:
            return
        painter.save()
        pen = QPen(QColor(self._line.color), max(1.0, self._line.width_px))
        pen.setCapStyle(Qt.PenCapStyle.RoundCap)
        pen.setJoinStyle(Qt.PenJoinStyle.RoundJoin)
        painter.setPen(pen)
        for index in range(1, len(self._points)):
            painter.drawLine(self._points[index - 1], self._points[index])
        painter.restore()
        label = self._label_rect()
        if label is not None:
            mid = self._points[len(self._points) // 2]
            text = format_distance_m(path_length_m(self._line.vertices))
            _paint_length_label(painter, mid, text, 1.0, painter.font())
        if self.isSelected() and len(self._points) >= 2:
            painter.setPen(QPen(QColor("#1565C0"), max(1.2, self._line.width_px + 1.6), Qt.PenStyle.DashLine))
            painter.setBrush(Qt.BrushStyle.NoBrush)
            for index in range(1, len(self._points)):
                painter.drawLine(self._points[index - 1], self._points[index])

    def _label_rect(self) -> QRectF | None:
        if (
            not self._show_length_here
            or not self._master_show_length
            or not self._line.show_length
            or len(self._points) < 2
        ):
            return None
        mid = self._points[len(self._points) // 2]
        text = format_distance_m(path_length_m(self._line.vertices))
        return length_label_rect(mid, text, 1.0)


class FreeTextItem(QGraphicsTextItem):
    """用户添加的文字。拖动改位置，双击改样式，Delete 删除。"""

    def __init__(self, text: str, style: TextStyle) -> None:
        super().__init__(text)
        self.style = style
        self._apply_style()
        self.setTextInteractionFlags(Qt.TextInteractionFlag.NoTextInteraction)
        self.setFlags(
            QGraphicsItem.GraphicsItemFlag.ItemIsMovable
            | QGraphicsItem.GraphicsItemFlag.ItemIsSelectable
            | QGraphicsItem.GraphicsItemFlag.ItemIsFocusable
        )
        self.setCursor(Qt.CursorShape.SizeAllCursor)
        self.setZValue(7)
        self.setToolTip("双击设置字体、字号、粗细和颜色。拖动调整位置，按 Delete 删除。")

    def apply(self, text: str, style: TextStyle) -> None:
        """改内容和外观。"""
        self.style = style
        self.setPlainText(text)
        self._apply_style()

    def _apply_style(self) -> None:
        font = QFont(self.style.family or _FONT)
        font.setPixelSize(max(8, int(self.style.pixel_size)))
        font.setBold(bool(self.style.bold))
        font.setItalic(bool(self.style.italic))
        self.setFont(font)
        self.setDefaultTextColor(QColor(self.style.color))


def _pixmap_from_path(path: str) -> QPixmap:
    """
    用 ``QImage`` 读自定义图标。

    预览和图例都走图片解码。``QPixmap`` 直接读文件在部分环境下会失败，
    失败后材料站就会退成圆点，和图例对不上。
    """
    if not path:
        return QPixmap()
    image = QImage(path)
    if image.isNull():
        return QPixmap()
    return QPixmap.fromImage(image)


def _draw_pixmap(painter: QPainter, rect: QRectF, pixmap: QPixmap) -> None:
    """把图标放进矩形，保持比例。"""
    fitted = pixmap.scaled(
        max(1, int(rect.width())),
        max(1, int(rect.height())),
        Qt.AspectRatioMode.KeepAspectRatio,
        Qt.TransformationMode.SmoothTransformation,
    )
    x = rect.left() + (rect.width() - fitted.width()) / 2
    y = rect.top() + (rect.height() - fitted.height()) / 2
    painter.drawPixmap(QPointF(x, y), fitted)
