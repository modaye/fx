"""奥维地图画布：平移、缩放，并把点、线和闭合环画在同一地理比例下。

## 为什么不用 ``QPainterPath``

20 万顶点的 ``QPainterPath`` 开抗锯齿后单帧要接近 2 秒——这是 Qt 描边路径在
大量顶点下的实际表现，不是配置问题。同样数据用 ``QPolygonF`` + ``drawPolyline``
约 230ms，差一个数量级。因此几何一律以多边形折线绘制。

## 为什么要按屏幕像素抽稀

顶点密到小于一个像素时，多出来的点只会拖慢描边，看不到任何差别。抽稀用**屏幕像素**
做阈值（不是地理距离），因此放大后细节自动回来，缩小后点数自动降到几万。

抽稀结果按缩放档位缓存：平移不重建，只有跨档位时才重算。拖动时不做任何几何运算。
"""

from __future__ import annotations

import math
from array import array

from PySide6.QtCore import QPointF, QTimer, Qt, Signal
from PySide6.QtGui import QColor, QFont, QPainter, QPen, QPixmap, QPolygonF, QTransform
from PySide6.QtWidgets import QWidget

from fx.services.ovital.model import GeometryKind, MapDocument, MapFeature

__all__ = ["OvitalMapCanvas"]

_PALETTE = ("#1976D2", "#00897B", "#6D4C41", "#7B1FA2", "#EF6C00", "#C62828")
_BACKGROUND = QColor("#F7F9FB")
_LABEL = QColor("#37474F")
_HALO = QColor(255, 255, 255, 230)
_SELECTED = QColor("#C62828")
_POINT_RADIUS = 3.0
_HIT_PIXELS = 8.0
_MIN_SCALE_RATIO = 1.0 / 80.0
_MAX_SCALE_RATIO = 80.0

#: 抽稀精度：相邻保留点在同一坐标轴上至少相差这么多屏幕像素。
_DEVIATION_PIXELS = 1.0
#: 交互（拖动、连续缩放）期间的抽稀精度。线条在动，粗一点看不出来，但能省一半帧时间。
_DEVIATION_PIXELS_FAST = 2.5
#: 缩放档位比例。档位内复用抽稀结果，跨档才重建。
_BUCKET_RATIO = 1.4
#: 每个地物最多保留几个档位的抽稀缓存，超了就丢掉旧档。
_BUCKET_CACHE_LIMIT = 6
#: 交互停止多久后重画高质量画面（毫秒）。太短会打断连续滚轮，太长会一直显示粗线。
_QUALITY_DELAY_MS = 140
#: 同一帧最多画多少个标注，避免密集成片时文字挤满视口。
_LABEL_LIMIT = 400
#: 标注避让的格子尺寸（像素）。同一格只画一个名字。
_LABEL_CELL_W = 64
_LABEL_CELL_H = 16


class _Part:
    """一段几何的投影缓存。坐标按 ``x0, y0, x1, y1 …`` 存在紧凑数组里。"""

    __slots__ = ("coords", "closed", "kind", "bounds", "_polys")

    def __init__(self, kind: GeometryKind, coords: array, closed: bool) -> None:
        self.kind = kind
        self.coords = coords
        self.closed = closed
        self.bounds = _flat_bounds(coords)
        self._polys: dict[tuple[int, bool], QPolygonF] = {}

    def polygon(self, bucket: int, bucket_scale: float, *, fast: bool = False) -> QPolygonF:
        """取该缩放档位（与画质）的折线。首次访问时才抽稀，之后复用。"""
        key = (bucket, fast)
        cached = self._polys.get(key)
        if cached is not None:
            return cached
        if len(self._polys) >= _BUCKET_CACHE_LIMIT:
            self._polys.clear()
        deviation = _DEVIATION_PIXELS_FAST if fast else _DEVIATION_PIXELS
        poly = _decimate(self.coords, deviation / bucket_scale, closed=self.closed)
        self._polys[key] = poly
        return poly


class _Item:
    """一个地物：颜色、若干几何段、以及标注锚点。"""

    __slots__ = ("color", "feature_id", "folder", "name", "parts", "points", "bounds", "label_anchor")

    def __init__(self, feature: MapFeature, color: QColor, cos_lat: float) -> None:
        self.feature_id = feature.id
        self.name = feature.name
        self.folder = feature.folder
        self.color = color
        self.parts: list[_Part] = []
        self.points: list[QPointF] = []
        min_x = min_y = max_x = max_y = None
        for part in feature.parts:
            vertices = part.vertices
            if not vertices:
                continue
            if part.kind is GeometryKind.POINT:
                for lon, lat in vertices:
                    self.points.append(QPointF(lon * cos_lat, lat))
            else:
                coords = array("d")
                for lon, lat in vertices:
                    coords.append(lon * cos_lat)
                    coords.append(lat)
                if len(coords) < 4:
                    continue
                self.parts.append(_Part(part.kind, coords, closed=part.kind is GeometryKind.RING))
        for extra in self.points:
            min_x, min_y, max_x, max_y = _merge_point(min_x, min_y, max_x, max_y, extra.x(), extra.y())
        for segment in self.parts:
            if segment.bounds is None:
                continue
            left, bottom, right, top = segment.bounds
            min_x, min_y, max_x, max_y = _merge_point(min_x, min_y, max_x, max_y, left, bottom)
            min_x, min_y, max_x, max_y = _merge_point(min_x, min_y, max_x, max_y, right, top)
        self.bounds = None if min_x is None else (min_x, min_y, max_x, max_y)
        # 标注优先挂在点上；只有面的地物（省界、水库）用外接矩形中心。
        if self.points:
            self.label_anchor = self.points[0]
        elif self.bounds is not None:
            self.label_anchor = QPointF((self.bounds[0] + self.bounds[2]) / 2, (self.bounds[1] + self.bounds[3]) / 2)
        else:
            self.label_anchor = None


class OvitalMapCanvas(QWidget):
    """显示一份 :class:`MapDocument`。左键拖动平移，滚轮缩放，单击选中地物。"""

    feature_selected = Signal(str)
    """单击命中的地物 id。点在空白处时发出空串。"""

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setAttribute(Qt.WidgetAttribute.WA_OpaquePaintEvent, True)
        self.setFocusPolicy(Qt.FocusPolicy.WheelFocus)
        self._document: MapDocument | None = None
        self._items: list[_Item] = []
        self._by_id: dict[str, _Item] = {}
        self._folder_colors: dict[str, QColor] = {}
        self._pens: dict[tuple[int, bool], QPen] = {}
        self._cos_lat = 1.0
        self._center_x = 0.0
        self._center_y = 0.0
        self._scale = 1.0
        self._fit_scale = 1.0
        self._needs_fit = False
        self._selected_id = ""
        self._show_labels = True
        self._panning = False
        self._moved = False
        self._press = QPointF()
        self._font = QFont("Microsoft YaHei", 8)
        self._interacting = False
        self._quality_timer = QTimer(self)
        self._quality_timer.setSingleShot(True)
        self._quality_timer.setInterval(_QUALITY_DELAY_MS)
        self._quality_timer.timeout.connect(self._leave_fast_mode)
        self._cache: QPixmap | None = None
        self._cache_scale = 0.0
        self._cache_center = (0.0, 0.0)
        self._cache_size = (0, 0)
        self._cache_selection = ""
        self._cache_labels = True

    @property
    def document(self) -> MapDocument | None:
        """当前文档。还没加载完成时为 ``None``。"""
        return self._document

    def set_document(self, document: MapDocument) -> None:
        """换成新文档，并在控件有尺寸时缩放到整图范围。"""
        self._document = document
        self._selected_id = ""
        self._invalidate_cache()
        self._rebuild(document)
        self._needs_fit = True
        self.fit_view()

    def color_for_folder(self, folder: str) -> QColor:
        """某个文件夹在画布上的颜色，对象列表用同一套颜色。"""
        return self._folder_colors.get(folder, QColor(_PALETTE[0]))

    def set_labels_visible(self, visible: bool) -> None:
        """是否绘制名称。缩小到全图时文字会互相压住，可按需关掉。"""
        if self._show_labels == visible:
            return
        self._show_labels = visible
        self._invalidate_cache()
        self.update()

    def select_feature(self, feature_id: str) -> None:
        """只高亮，不改变当前视野。"""
        if self._selected_id == feature_id:
            return
        self._selected_id = feature_id
        self._invalidate_cache()
        self.update()

    def focus_feature(self, feature_id: str) -> None:
        """高亮并把视野缩到这个地物上。"""
        item = self._by_id.get(feature_id)
        self._selected_id = feature_id
        self._invalidate_cache()
        if item is None or item.bounds is None:
            self.update()
            return
        self._fit_bounds(item.bounds)
        self.update()

    def fit_view(self) -> None:
        """缩放到整图。控件还没有尺寸时先记下，等显示出来再做。"""
        bounds = self._document_bounds()
        if bounds is None:
            self.update()
            return
        self._fit_bounds(bounds)

    def zoom_by(self, factor: float) -> None:
        """以视口中心缩放。``factor`` 大于 1 为放大。"""
        self._zoom_at(self.width() / 2, self.height() / 2, factor)

    def resizeEvent(self, event) -> None:  # noqa: ANN001, N802
        super().resizeEvent(event)
        self._invalidate_cache()
        if self._needs_fit:
            self.fit_view()

    def showEvent(self, event) -> None:  # noqa: ANN001, N802
        super().showEvent(event)
        if self._needs_fit:
            self.fit_view()

    def paintEvent(self, _event) -> None:  # noqa: N802
        painter = QPainter(self)
        painter.fillRect(self.rect(), _BACKGROUND)
        if not self._items or self._scale <= 0:
            painter.end()
            return
        if self._interacting:
            # 拖动和连续缩放期间只求跟手：不抗锯齿、粗抽稀、不画标注。
            self._paint_scene(painter, fast=True, with_labels=False)
            painter.end()
            return
        pixmap = self._still_pixmap()
        if pixmap is not None:
            painter.drawPixmap(0, 0, pixmap)
            painter.end()
            return
        self._paint_scene(painter, fast=False, with_labels=self._show_labels)
        painter.end()

    def _paint_scene(self, painter: QPainter, *, fast: bool, with_labels: bool) -> None:
        """画一幅完整画面。``fast`` 为真时降低画质换帧率。"""
        painter.setRenderHint(QPainter.RenderHint.Antialiasing, not fast)
        bucket, bucket_scale = self._bucket()
        visible = self._visible_world_rect()
        selected = self._by_id.get(self._selected_id)
        self._paint_segments(painter, bucket, bucket_scale, visible, skip=selected, fast=fast)
        self._paint_points(painter, visible)
        if selected is not None:
            self._paint_selected(painter, selected, bucket, bucket_scale, visible, fast=fast)
        if with_labels:
            self._paint_labels(painter, visible)

    def _still_pixmap(self) -> QPixmap | None:
        """
        静止画面的位图缓存。

        视野不变时重绘（窗口露出、鼠标移过、被其它窗口遮挡后恢复）直接贴图，
        不再重算描边。视野、尺寸或标注开关变化时缓存自动失效。
        """
        if self._cache is not None and self._cache_valid():
            return self._cache
        size = self.size()
        if size.width() <= 0 or size.height() <= 0:
            return None
        pixmap = QPixmap(size)
        pixmap.fill(_BACKGROUND)
        painter = QPainter(pixmap)
        self._paint_scene(painter, fast=False, with_labels=self._show_labels)
        painter.end()
        self._cache = pixmap
        self._cache_scale = self._scale
        self._cache_center = (self._center_x, self._center_y)
        self._cache_size = (size.width(), size.height())
        self._cache_selection = self._selected_id
        self._cache_labels = self._show_labels
        return self._cache

    def _cache_valid(self) -> bool:
        """缓存是否仍对应当前视野、尺寸、选中项和标注开关。"""
        return (
            self._cache is not None
            and self._cache_scale == self._scale
            and self._cache_center == (self._center_x, self._center_y)
            and self._cache_size == (self.width(), self.height())
            and self._cache_selection == self._selected_id
            and self._cache_labels == self._show_labels
        )

    def _invalidate_cache(self) -> None:
        """视野或画质相关状态变了，丢掉位图缓存。"""
        self._cache = None

    def _begin_interaction(self) -> None:
        """进入低画质模式，并在交互停止后自动恢复高质量画面。"""
        self._invalidate_cache()
        self._interacting = True
        self._quality_timer.start()

    def _leave_fast_mode(self) -> None:
        """交互结束：重画一帧高质量画面。"""
        if not self._interacting:
            return
        self._interacting = False
        self.update()

    # ------------------------------------------------------------- 交互事件

    def wheelEvent(self, event) -> None:  # noqa: ANN001, N802
        steps = event.angleDelta().y() / 120.0
        if steps:
            pos = event.position()
            self._begin_interaction()
            self._zoom_at(pos.x(), pos.y(), 1.15**steps)
        event.accept()

    def mousePressEvent(self, event) -> None:  # noqa: ANN001, N802
        if event.button() == Qt.MouseButton.LeftButton:
            self._panning = True
            self._moved = False
            self._press = event.position()
            self.setCursor(Qt.CursorShape.ClosedHandCursor)
        super().mousePressEvent(event)

    def mouseMoveEvent(self, event) -> None:  # noqa: ANN001, N802
        if self._panning and self._scale > 0:
            pos = event.position()
            delta = pos - self._press
            if abs(delta.x()) + abs(delta.y()) > 3:
                self._moved = True
                self._begin_interaction()
            self._press = pos
            self._center_x -= delta.x() / self._scale
            self._center_y += delta.y() / self._scale
            self._needs_fit = False
            self._invalidate_cache()
            self.update()
        super().mouseMoveEvent(event)

    def mouseReleaseEvent(self, event) -> None:  # noqa: ANN001, N802
        if event.button() == Qt.MouseButton.LeftButton and self._panning:
            self._panning = False
            self.setCursor(Qt.CursorShape.ArrowCursor)
            if not self._moved:
                pos = event.position()
                self._selected_id = self._pick(pos.x(), pos.y())
                self._invalidate_cache()
                self.update()
                self.feature_selected.emit(self._selected_id)
            # 松手后立刻出一帧高质量画面，不必等满延迟。
            self._quality_timer.start(0)
        super().mouseReleaseEvent(event)

    def mouseDoubleClickEvent(self, event) -> None:  # noqa: ANN001, N802
        if event.button() == Qt.MouseButton.LeftButton:
            pos = event.position()
            feature_id = self._pick(pos.x(), pos.y())
            if feature_id:
                self.focus_feature(feature_id)
                self.feature_selected.emit(feature_id)
        super().mouseDoubleClickEvent(event)

    # --------------------------------------------------------------- 绘制

    def _paint_segments(
        self,
        painter: QPainter,
        bucket: int,
        bucket_scale: float,
        visible: tuple[float, float, float, float],
        *,
        skip: _Item | None,
        fast: bool = False,
    ) -> None:
        """按地物逐个描边。颜色相同的相邻地物共用一个 ``QPen``，减少状态切换。"""
        transform = self._view_transform()
        painter.save()
        painter.setTransform(transform)
        painter.setBrush(Qt.BrushStyle.NoBrush)
        paint_segment = painter.drawPolyline
        current_pen_key = -1
        for item in self._items:
            if item is skip or not item.parts:
                continue
            pen_key = item.color.rgb()
            if pen_key != current_pen_key:
                painter.setPen(self._pen(item.color, selected=False))
                current_pen_key = pen_key
            for part in item.parts:
                if not _bounds_visible(part.bounds, visible):
                    continue
                paint_segment(part.polygon(bucket, bucket_scale, fast=fast))
        painter.restore()

    def _paint_selected(
        self,
        painter: QPainter,
        item: _Item,
        bucket: int,
        bucket_scale: float,
        visible: tuple[float, float, float, float],
        *,
        fast: bool = False,
    ) -> None:
        """选中地物单独再描一遍，避免为了高亮重排其它地物。"""
        if not item.parts:
            return
        painter.save()
        painter.setTransform(self._view_transform())
        painter.setBrush(Qt.BrushStyle.NoBrush)
        painter.setPen(self._pen(_SELECTED, selected=True))
        for part in item.parts:
            if not _bounds_visible(part.bounds, visible):
                continue
            painter.drawPolyline(part.polygon(bucket, bucket_scale, fast=fast))
        painter.restore()

    def _paint_points(self, painter: QPainter, visible: tuple[float, float, float, float]) -> None:
        """点按屏幕坐标画圆。数量远小于折线顶点，逐个换算不影响帧率。"""
        painter.save()
        painter.setPen(Qt.PenStyle.NoPen)
        radius = _POINT_RADIUS
        for item in self._items:
            if not item.points or not _bounds_visible(item.bounds, visible):
                continue
            painter.setBrush(_SELECTED if item.feature_id == self._selected_id else item.color)
            for point in item.points:
                screen = self._world_to_screen(point.x(), point.y())
                painter.drawEllipse(screen, radius, radius)
        painter.restore()

    def _paint_labels(self, painter: QPainter, visible: tuple[float, float, float, float]) -> None:
        """标注按格子避让。格子先占先得，密集成片时不至于糊成一团。"""
        painter.save()
        painter.setFont(self._font)
        occupied: set[tuple[int, int]] = set()
        drawn = 0
        for item in self._items:
            if drawn >= _LABEL_LIMIT:
                break
            anchor = item.label_anchor
            if anchor is None or not item.name or not _bounds_visible(item.bounds, visible):
                continue
            screen = self._world_to_screen(anchor.x(), anchor.y())
            if not self.rect().contains(int(screen.x()), int(screen.y())):
                continue
            cell = (int(screen.x()) // _LABEL_CELL_W, int(screen.y()) // _LABEL_CELL_H)
            if cell in occupied and item.feature_id != self._selected_id:
                continue
            occupied.add(cell)
            _draw_label(painter, item.name, screen)
            drawn += 1
        painter.restore()

    # --------------------------------------------------------- 坐标与视图

    def _rebuild(self, document: MapDocument) -> None:
        bounds = document.bounds()
        if bounds is None:
            self._cos_lat = 1.0
        else:
            mean_lat = math.radians((bounds[1] + bounds[3]) * 0.5)
            self._cos_lat = max(math.cos(mean_lat), 0.2)
        folders: list[str] = []
        for feature in document.features:
            key = feature.folder or feature.id
            if key not in folders:
                folders.append(key)
        self._folder_colors = {key: QColor(_PALETTE[index % len(_PALETTE)]) for index, key in enumerate(folders)}
        self._items = []
        self._by_id = {}
        self._pens = {}
        for feature in document.features:
            key = feature.folder or feature.id
            item = _Item(feature, self._folder_colors[key], self._cos_lat)
            if item.bounds is None:
                continue
            self._items.append(item)
            self._by_id[feature.id] = item

    def _document_bounds(self) -> tuple[float, float, float, float] | None:
        """整图在投影平面上的范围。"""
        min_x = min_y = max_x = max_y = None
        for item in self._items:
            if item.bounds is None:
                continue
            left, bottom, right, top = item.bounds
            min_x, min_y, max_x, max_y = _merge_point(min_x, min_y, max_x, max_y, left, bottom)
            min_x, min_y, max_x, max_y = _merge_point(min_x, min_y, max_x, max_y, right, top)
        if min_x is None or min_y is None or max_x is None or max_y is None:
            return None
        return min_x, min_y, max_x, max_y

    def _fit_bounds(self, bounds: tuple[float, float, float, float]) -> None:
        width = self.width()
        height = self.height()
        if width < 20 or height < 20:
            self._needs_fit = True
            return
        min_x, min_y, max_x, max_y = bounds
        span_x = max(max_x - min_x, 1e-9)
        span_y = max(max_y - min_y, 1e-9)
        pad = 36.0
        self._scale = min((width - pad * 2) / span_x, (height - pad * 2) / span_y)
        self._fit_scale = self._scale
        self._center_x = (min_x + max_x) / 2
        self._center_y = (min_y + max_y) / 2
        self._needs_fit = False
        self._invalidate_cache()
        self.update()

    def _zoom_at(self, sx: float, sy: float, factor: float) -> None:
        if self._scale <= 0 or factor <= 0:
            return
        world_x, world_y = self._screen_to_world(sx, sy)
        target = self._scale * factor
        low = self._fit_scale * _MIN_SCALE_RATIO
        high = self._fit_scale * _MAX_SCALE_RATIO
        new_scale = min(max(target, low), high)
        if new_scale == self._scale:
            return
        self._scale = new_scale
        self._center_x = world_x - (sx - self.width() / 2) / self._scale
        self._center_y = world_y + (sy - self.height() / 2) / self._scale
        self._needs_fit = False
        self._invalidate_cache()
        self.update()

    def _bucket(self) -> tuple[int, float]:
        """当前缩放落在哪一档，以及该档的代表比例。档位内抽稀结果可复用。"""
        index = int(round(math.log(max(self._scale, 1e-12)) / math.log(_BUCKET_RATIO)))
        return index, _BUCKET_RATIO**index

    def _visible_world_rect(self) -> tuple[float, float, float, float]:
        """视口四角对应的世界坐标范围。"""
        half_w = self.width() / (2 * self._scale)
        half_h = self.height() / (2 * self._scale)
        return (self._center_x - half_w, self._center_y - half_h, self._center_x + half_w, self._center_y + half_h)

    def _view_transform(self) -> QTransform:
        transform = QTransform()
        transform.translate(self.width() / 2, self.height() / 2)
        transform.scale(self._scale, -self._scale)
        transform.translate(-self._center_x, -self._center_y)
        return transform

    def _screen_to_world(self, sx: float, sy: float) -> tuple[float, float]:
        world_x = self._center_x + (sx - self.width() / 2) / self._scale
        world_y = self._center_y - (sy - self.height() / 2) / self._scale
        return world_x, world_y

    def _world_to_screen(self, x: float, y: float) -> QPointF:
        sx = self.width() / 2 + (x - self._center_x) * self._scale
        sy = self.height() / 2 - (y - self._center_y) * self._scale
        return QPointF(sx, sy)

    def _pen(self, color: QColor, *, selected: bool) -> QPen:
        """线宽固定为屏幕像素，缩放时不会跟着变粗。同色笔缓存复用。"""
        key = (color.rgb(), selected)
        pen = self._pens.get(key)
        if pen is not None:
            return pen
        pen = QPen(_SELECTED if selected else color)
        pen.setCosmetic(True)
        pen.setWidthF(2.6 if selected else 1.4)
        self._pens[key] = pen
        return pen

    # ------------------------------------------------------------- 命中测试

    def _pick(self, sx: float, sy: float) -> str:
        """找光标附近的最近地物。用当前的抽稀结果，因此点得再多也不慢。"""
        bucket, bucket_scale = self._bucket()
        visible = self._visible_world_rect()
        best_id = ""
        best_distance = _HIT_PIXELS
        for item in self._items:
            if item.bounds is None or not _bounds_visible(item.bounds, visible):
                continue
            screen_bounds = self._screen_bounds(item.bounds)
            if (
                sx < screen_bounds[0] - _HIT_PIXELS
                or sx > screen_bounds[2] + _HIT_PIXELS
                or sy < screen_bounds[1] - _HIT_PIXELS
                or sy > screen_bounds[3] + _HIT_PIXELS
            ):
                continue
            for point in item.points:
                screen = self._world_to_screen(point.x(), point.y())
                distance = math.hypot(screen.x() - sx, screen.y() - sy)
                if distance < best_distance:
                    best_distance = distance
                    best_id = item.feature_id
            for part in item.parts:
                distance = self._segment_distance(part.polygon(bucket, bucket_scale), part.closed, sx, sy)
                if distance < best_distance:
                    best_distance = distance
                    best_id = item.feature_id
        return best_id

    def _screen_bounds(self, bounds: tuple[float, float, float, float]) -> tuple[float, float, float, float]:
        """世界范围换成屏幕范围。``y`` 轴翻转，因此上下要取反。"""
        left, bottom, right, top = bounds
        x1 = self.width() / 2 + (left - self._center_x) * self._scale
        x2 = self.width() / 2 + (right - self._center_x) * self._scale
        y1 = self.height() / 2 - (top - self._center_y) * self._scale
        y2 = self.height() / 2 - (bottom - self._center_y) * self._scale
        return x1, y1, x2, y2

    def _segment_distance(self, poly: QPolygonF, closed: bool, sx: float, sy: float) -> float:
        """折线到光标的最近屏幕距离。超出阈值的段直接跳过，不参与开方。"""
        count = poly.count()
        if count < 2:
            return math.inf
        best = math.inf
        prev_x = self.width() / 2 + (poly.at(0).x() - self._center_x) * self._scale
        prev_y = self.height() / 2 - (poly.at(0).y() - self._center_y) * self._scale
        limit_sq = _HIT_PIXELS * _HIT_PIXELS
        for index in range(1, count + (1 if closed else 0)):
            point = poly.at(index % count)
            cur_x = self.width() / 2 + (point.x() - self._center_x) * self._scale
            cur_y = self.height() / 2 - (point.y() - self._center_y) * self._scale
            distance = _segment_distance_sq(prev_x, prev_y, cur_x, cur_y, sx, sy)
            if distance < limit_sq and distance < best * best:
                best = math.sqrt(distance)
                limit_sq = best * best
            prev_x, prev_y = cur_x, cur_y
        return best


def _decimate(coords: array, threshold: float, *, closed: bool) -> QPolygonF:
    """按阈值抽稀顶点，结果仍是世界坐标。

    只保留与上一个保留点至少相差 ``threshold`` 的点，因此原始形状的偏差不超过
    ``threshold``。首尾点始终保留：闭合环必须闭合，开口折线不能改端点。
    """
    points: list[QPointF] = [QPointF(coords[0], coords[1])]
    last_x = coords[0]
    last_y = coords[1]
    total = len(coords) // 2
    for index in range(1, total):
        x = coords[2 * index]
        y = coords[2 * index + 1]
        if abs(x - last_x) >= threshold or abs(y - last_y) >= threshold:
            points.append(QPointF(x, y))
            last_x = x
            last_y = y
    end_x = coords[-2]
    end_y = coords[-1]
    if points[-1].x() != end_x or points[-1].y() != end_y:
        points.append(QPointF(end_x, end_y))
    if closed and (points[0].x() != end_x or points[0].y() != end_y):
        points.append(points[0])
    return QPolygonF(points)


def _flat_bounds(coords: array) -> tuple[float, float, float, float] | None:
    """紧凑坐标数组的外接矩形。"""
    if len(coords) < 2:
        return None
    xs = coords[0::2]
    ys = coords[1::2]
    return min(xs), min(ys), max(xs), max(ys)


def _merge_point(min_x, min_y, max_x, max_y, x: float, y: float):  # noqa: ANN001
    """把一个点并进外接矩形。首次调用时四个值都为 ``None``。"""
    if min_x is None:
        return x, y, x, y
    return min(min_x, x), min(min_y, y), max(max_x, x), max(max_y, y)


def _bounds_visible(bounds: tuple[float, float, float, float] | None, visible: tuple[float, float, float, float]) -> bool:
    """外接矩形是否与视口相交。视口外的东西完全不参与绘制。"""
    if bounds is None:
        return False
    return not (
        bounds[2] < visible[0] or bounds[0] > visible[2] or bounds[3] < visible[1] or bounds[1] > visible[3]
    )


def _draw_label(painter: QPainter, text: str, anchor: QPointF) -> None:
    """白边再写深色字，标在锚点右上方。"""
    origin = QPointF(anchor.x() + 6, anchor.y() - 4)
    painter.setPen(_HALO)
    for dx, dy in ((-1, 0), (1, 0), (0, -1), (0, 1)):
        painter.drawText(origin + QPointF(dx, dy), text)
    painter.setPen(_LABEL)
    painter.drawText(origin, text)


def _segment_distance_sq(x1: float, y1: float, x2: float, y2: float, sx: float, sy: float) -> float:
    """光标到线段的距离平方。保留平方是为了少开方。"""
    dx = x2 - x1
    dy = y2 - y1
    length_sq = dx * dx + dy * dy
    if length_sq <= 1e-9:
        ex = sx - x1
        ey = sy - y1
        return ex * ex + ey * ey
    ratio = ((sx - x1) * dx + (sy - y1) * dy) / length_sq
    if ratio < 0.0:
        ratio = 0.0
    elif ratio > 1.0:
        ratio = 1.0
    ex = sx - (x1 + ratio * dx)
    ey = sy - (y1 + ratio * dy)
    return ex * ex + ey * ey
