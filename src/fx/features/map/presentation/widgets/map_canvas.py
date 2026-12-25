"""奥维地图画布：平移、缩放、走廊放平，并把点、线和闭合环叠在卫星瓦片上。

坐标先投到 Web 墨卡托，和 XYZ 瓦片同一套平面。最长折线默认转到水平方向
（起点在左、终点在右），北朝上时一条南北向线路会竖满屏幕，和奥维里放平的视图对不上。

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

from PySide6.QtCore import QPointF, Qt, QTimer, Signal
from PySide6.QtGui import (
    QColor,
    QContextMenuEvent,
    QFont,
    QPainter,
    QPen,
    QPixmap,
    QPolygonF,
    QTransform,
)
from PySide6.QtWidgets import QDialog, QMenu, QWidget

from fx.features.map.presentation.drawing import (
    KEY_MASTER,
    NameVisibility,
)
from fx.features.map.presentation.drawing import (
    LineStyle,
    feature_style_key,
    normalize_visible_line_keys,
)
from fx.features.map.application.api import (
    GeometryKind,
    MapDocument,
    MapFeature,
    SourceCrs,
)
from fx.features.map.application.api import AnnotationDocument, LineAnnotation
from fx.features.map.presentation.drawing import SymbolLibrary
from fx.features.map.presentation.widgets.line_style_dialog import LineStyleDialog
from fx.features.map.application.api import (
    MapCamera,
    WebMercatorProjector,
    corridor_rotation,
    covering_tiles,
    mercator_to_lonlat,
    zoom_for_scale,
)
from fx.features.map.presentation.widgets.annotation_controller import AnnotationController, InteractionMode
from fx.features.map.presentation.widgets.tile_layer import XyzTileLayer
from fx.features.map.presentation.widgets.symbol_palette import SYMBOL_MIME_TYPE

__all__ = ["OvitalMapCanvas"]

_PALETTE = ("#1976D2", "#00897B", "#6D4C41", "#7B1FA2", "#EF6C00", "#C62828")
_BACKGROUND = QColor("#F7F9FB")
_LABEL = QColor("#37474F")
_HALO = QColor(255, 255, 255, 230)
_SELECTED = QColor("#C62828")
_POINT_RADIUS = 3.0
_HIT_PIXELS = 8.0
_DEFAULT_LINE_WIDTH = 1.4
"""文件没声明线宽时用的屏幕像素宽度。"""

_MIN_LINE_WIDTH = 1.0
_MAX_LINE_WIDTH = 6.0
"""KML 里的线宽是设备无关像素，映射到屏幕上要限幅，否则宽线会盖住整条走廊。"""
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
_SCREEN_MARGIN = 8.0
"""判定「在屏幕上」时允许的余量（像素），避免边缘标注被误裁。"""
_SCREEN_CLAMP = 1.0e7
"""屏幕坐标参与整数运算前的夹取范围，远离 ``int32`` 上限，杜绝溢出。"""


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
    """一个地物：颜色、线宽、若干几何段、以及标注锚点。"""

    __slots__ = (
        "bounds",
        "color",
        "feature_id",
        "folder",
        "base_color",
        "base_width",
        "label_anchor",
        "line_width",
        "name",
        "parts",
        "points",
        "style_key",
    )

    def __init__(
        self,
        feature: MapFeature,
        color: QColor,
        projector: WebMercatorProjector,
        line_width: float = _DEFAULT_LINE_WIDTH,
    ) -> None:
        self.feature_id = feature.id
        self.name = feature.name
        self.folder = feature.folder
        self.style_key = feature_style_key(feature.folder, feature.name)
        self.base_color = QColor(color)
        self.base_width = line_width
        self.color = color
        self.line_width = line_width
        self.parts: list[_Part] = []
        self.points: list[QPointF] = []
        min_x = min_y = max_x = max_y = None
        for part in feature.parts:
            vertices = part.vertices
            if not vertices:
                continue
            if part.kind is GeometryKind.POINT:
                xs, ys = projector.project_vertices(vertices)
                self.points.extend(QPointF(float(x), float(y)) for x, y in zip(xs, ys, strict=True))
            else:
                coords = projector.project_flat(vertices)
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

    annotation_changed = Signal()
    """标注数据被修改（新增、移动、删除）。页签据此标记未保存。"""

    annotation_selected = Signal(str)
    """选中的标注 id。取消选中时发出空串。"""

    region_selected = Signal(object)
    """框选完成，携带 :class:`~fx.features.map.presentation.widgets.annotation_controller.SelectionRect`。"""

    def __init__(self, parent: QWidget | None = None, *, basemap: bool = True) -> None:
        super().__init__(parent)
        self.setAttribute(Qt.WidgetAttribute.WA_OpaquePaintEvent, True)
        self.setFocusPolicy(Qt.FocusPolicy.WheelFocus)
        self.setMouseTracking(True)
        self._document: MapDocument | None = None
        self._items: list[_Item] = []
        self._by_id: dict[str, _Item] = {}
        self._folder_colors: dict[str, QColor] = {}
        self._pens: dict[tuple[int, bool], QPen] = {}
        self._camera = MapCamera()
        self._projector = WebMercatorProjector(SourceCrs.WGS84)
        self._crs_override: SourceCrs | None = None
        self._fit_scale = 1.0
        self._needs_fit = False
        self._flatten = True
        self._has_corridor = False
        self._corridor_rotation = 0.0
        self._basemap = basemap
        self._tiles: XyzTileLayer | None = None
        self._selected_id = ""
        self._show_labels = True
        self._name_visibility = NameVisibility()
        self._show_points = True
        self._visible_line_keys: tuple[str, ...] | None = None
        self._line_style_overrides: dict[str, tuple[str, float]] = {}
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
        self._cache_view: tuple[float, float, float, float, bool] | None = None
        self._cache_size = (0, 0)
        self._cache_selection = ""
        self._cache_labels = True
        self._cache_name_keys: tuple[str, ...] = ()
        self._cache_points = True
        self._cache_line_keys: tuple[str, ...] = ()
        self._cache_symbol_sizes: tuple[tuple[str, int], ...] = ()
        self._annotations: AnnotationController | None = None
        self.setAcceptDrops(True)
        if basemap:
            self._ensure_tile_layer()

    @property
    def _center_x(self) -> float:
        return self._camera.center_x

    @_center_x.setter
    def _center_x(self, value: float) -> None:
        self._camera.center_x = value

    @property
    def _center_y(self) -> float:
        return self._camera.center_y

    @_center_y.setter
    def _center_y(self, value: float) -> None:
        self._camera.center_y = value

    @property
    def _scale(self) -> float:
        return self._camera.scale

    @_scale.setter
    def _scale(self, value: float) -> None:
        self._camera.scale = value

    @property
    def document(self) -> MapDocument | None:
        """当前文档。还没加载完成时为 ``None``。"""
        return self._document

    @property
    def has_corridor(self) -> bool:
        """文档里有折线时才有“放平”的方向。只有点或面时开关不起作用。"""
        return self._has_corridor

    @property
    def map_rotation(self) -> float:
        """当前地图绕视口中心的逆时针旋转角（弧度）。指北针据此保持真北。"""
        return float(self._camera.rotation)

    def set_corridor_flat(self, enabled: bool) -> None:
        """
        是否把最长折线转到水平方向。

        打开时起点在左、终点在右。关掉则恢复北朝上，并重新适应范围。
        """
        enabled = bool(enabled)
        self._flatten = enabled
        self._camera.set_rotation(self._corridor_rotation if enabled else 0.0)
        self.fit_view()

    def set_basemap_enabled(self, enabled: bool) -> None:
        """是否在线路下面铺卫星瓦片。没有网络时仍显示线路。"""
        enabled = bool(enabled)
        if self._basemap == enabled:
            return
        self._basemap = enabled
        if enabled:
            self._ensure_tile_layer()
        self._invalidate_cache()
        self.update()

    def set_source_crs(self, crs: SourceCrs | None) -> None:
        """
        覆盖文件里的坐标系。``None`` 表示跟随 ``OvCoordType``。

        广元这类工程通常标的是 CGCS2000，和 WGS84 几乎重合。只有文件实际是
        GCJ-02 时，纠偏才会把线路挪几百米，贴回卫星影像上的山谷。
        """
        self._crs_override = crs
        if self._document is None:
            return
        self._project_document(self._document)
        self.fit_view()

    def project_lonlat(self, lon: float, lat: float) -> tuple[float, float]:
        """当前纠偏规则下的墨卡托坐标。点选测试和外部对齐都走这一条。"""
        return self._projector.project_one(lon, lat)

    def screen_to_world(self, sx: float, sy: float) -> tuple[float, float]:
        """
        屏幕像素 → 墨卡托米。

        公开给标注层用：落点时要把光标位置换算成经纬度存进 KML。
        """
        return self._screen_to_world(sx, sy)

    def world_to_screen(self, x: float, y: float) -> QPointF:
        """墨卡托米 → 屏幕像素。公开版本，供标注层定位图标。"""
        return self._world_to_screen(x, y)

    def set_document(self, document: MapDocument) -> None:
        """换成新文档，并在控件有尺寸时缩放到整图范围。"""
        self._document = document
        self._selected_id = ""
        self._project_document(document)
        self._needs_fit = True
        self.fit_view()

    def _project_document(self, document: MapDocument) -> None:
        """按当前坐标系把地物投到墨卡托，并更新走廊方向。"""
        self._projector = WebMercatorProjector(self._effective_crs(document))
        rotation = corridor_rotation(document, self._projector)
        self._has_corridor = rotation is not None
        self._corridor_rotation = 0.0 if rotation is None else rotation
        self._camera.set_rotation(self._corridor_rotation if self._flatten else 0.0)
        self._rebuild(document)
        self._invalidate_cache()

    def effective_crs(self) -> SourceCrs | None:
        """出图使用的坐标系：用户覆盖优先，否则用文件声明。"""
        if self._document is None:
            return self._crs_override
        return self._effective_crs(self._document)

    def _effective_crs(self, document: MapDocument) -> SourceCrs:
        if self._crs_override is not None:
            return self._crs_override
        return document.source_crs

    def _ensure_tile_layer(self) -> None:
        if self._tiles is not None:
            return
        self._tiles = XyzTileLayer(self)
        self._tiles.tiles_ready.connect(self._on_tiles_ready)

    def _on_tiles_ready(self) -> None:
        if not self._basemap:
            return
        self._invalidate_cache()
        self.update()

    def color_for_folder(self, folder: str) -> QColor:
        """某个文件夹在画布上的颜色，对象列表用同一套颜色。"""
        return self._folder_colors.get(folder, QColor(_PALETTE[0]))

    def _feature_color(self, feature: MapFeature, fallback: QColor) -> tuple[QColor, float]:
        """
        地物实际使用的颜色与线宽。

        文件里声明了 ``LineStyle`` 就照它画，这样同一条走廊里的青、黄、蓝、紫能和奥维对上；
        没声明时回退到文件夹配色，保证没有样式的文件也有区分度。
        """
        style = feature.style
        if style is None or style.is_empty:
            return fallback, _DEFAULT_LINE_WIDTH
        color = QColor(style.color)
        color.setAlphaF(max(0.0, min(1.0, style.opacity)))
        width = _DEFAULT_LINE_WIDTH
        if style.width is not None:
            width = min(max(style.width, _MIN_LINE_WIDTH), _MAX_LINE_WIDTH)
        # 奥维路径线常见宽 1。卫星底图上 1 像素几乎看不见，路径至少画到 2.4。
        if any(part.kind is not GeometryKind.POINT for part in feature.parts):
            width = max(width, 2.4)
        return color, width

    def set_labels_visible(self, visible: bool) -> None:
        """总开关：是否绘制名称。关掉后点位仍可单独保留。细项走 ``set_name_visibility``。"""
        visibility = self._name_visibility.reveal((KEY_MASTER,)) if visible else self._name_visibility.conceal(KEY_MASTER)
        self.set_name_visibility(visibility)

    def set_name_visibility(self, visibility: NameVisibility) -> None:
        """按名称树的隐藏键决定画哪些名字。"""
        show_labels = KEY_MASTER not in visibility.hidden
        if visibility.hidden == self._name_visibility.hidden and show_labels == self._show_labels:
            return
        self._name_visibility = visibility
        self._show_labels = show_labels
        if self._annotations is not None:
            self._annotations.set_name_visibility(visibility)
        self._invalidate_cache()
        self.update()

    def set_points_visible(self, visible: bool) -> None:
        """是否绘制塔位圆点。"""
        if self._show_points == visible:
            return
        self._show_points = visible
        self._invalidate_cache()
        self.update()

    def set_visible_line_keys(self, keys: tuple[str, ...] | list[str]) -> None:
        """按图例勾选决定画哪些项目线路。空列表表示一项都不画。"""
        normalized = tuple(keys)
        if normalized == self._visible_line_keys:
            return
        self._visible_line_keys = normalized
        self._invalidate_cache()
        self.update()

    def set_line_style_overrides(self, styles: dict[str, tuple[str, float]]) -> None:
        """
        套用图例里改过的线条颜色和线宽。

        没改过的种类仍用文件样式或文件夹配色，和出图页读同一份会话。
        """
        normalized = {
            str(key): (str(color), float(width))
            for key, (color, width) in styles.items()
            if key and width > 0
        }
        if normalized == self._line_style_overrides:
            return
        self._line_style_overrides = normalized
        self._apply_line_style_overrides()
        self._invalidate_cache()
        self.update()

    def _apply_line_style_overrides(self) -> None:
        """先回到文件样式，再盖上会话里改过的种类。"""
        self._pens = {}
        for item in self._items:
            item.color = QColor(item.base_color)
            item.line_width = item.base_width
            override = self._line_style_overrides.get(item.style_key)
            if override is None or not item.parts:
                continue
            item.color = QColor(override[0])
            item.line_width = override[1]

    def _object_visible(self, item: _Item) -> bool:
        """这一条项目线或范围现在要不要画。塔位点不受线路勾选影响。"""
        if not item.parts:
            return True
        if self._visible_line_keys is None:
            return True
        allowed = normalize_visible_line_keys(self._visible_line_keys)
        return item.style_key in allowed

    # ------------------------------------------------------------- 标注层

    def enable_annotations(
        self,
        library: SymbolLibrary,
        document: AnnotationDocument | None = None,
    ) -> AnnotationController:
        """
        打开标注层。

        标注坐标一律按 WGS84 处理，与地图文件自身的坐标系无关：用户是在
        **看到正确位置之后**点的图标，那时屏幕上已经是纠偏后的正确位置。

        参数:
            library: 符号库，用于解析图标。
            document: 已有的标注。``None`` 表示从空开始。

        返回:
            :class:`AnnotationController`，页签用它增删与切换模式。
        """
        projector = WebMercatorProjector(SourceCrs.WGS84)
        controller = AnnotationController(
            self,
            projector.project_one,
            lambda x, y: _unproject(projector, x, y),
            parent=self,
        )
        controller.set_library(library)
        if document is not None:
            controller.set_document(document)
        controller.changed.connect(self.annotation_changed.emit)
        controller.selection_changed.connect(self.annotation_selected.emit)
        controller.region_selected.connect(self._on_region_selected)
        controller.mode_changed.connect(self._on_annotation_mode_changed)
        self._annotations = controller
        controller.set_name_visibility(self._name_visibility)
        controller.line_edit_requested.connect(self._edit_annotation_line)
        self._invalidate_cache()
        if self._needs_fit or self._scale <= 0:
            self.fit_view()
        self.update()
        return controller

    @property
    def annotations(self) -> AnnotationController | None:
        """标注控制器。没开启标注层时为 ``None``。"""
        return self._annotations

    def set_annotation_mode(self, mode: InteractionMode) -> None:
        """切换查看 / 框选 / 量距 / 画线 / 落点模式。"""
        if self._annotations is None:
            return
        self._annotations.set_mode(mode)
        self.setFocus(Qt.FocusReason.OtherFocusReason)

    def _on_annotation_mode_changed(self, mode: object) -> None:
        """控制器切模式时同步光标（含内部提交画线后回到 VIEW）。"""
        cross_modes = {
            InteractionMode.SELECT,
            InteractionMode.MEASURE,
            InteractionMode.DRAW_LINE,
            InteractionMode.DRAW_CURVE,
            InteractionMode.PLACE_PIN,
        }
        active = mode if isinstance(mode, InteractionMode) else InteractionMode.VIEW
        self.setCursor(
            Qt.CursorShape.CrossCursor if active in cross_modes else Qt.CursorShape.ArrowCursor
        )

    def _on_region_selected(self, selection) -> None:  # noqa: ANN001
        """框选完成：把范围发给页签，并自动切回查看模式。"""
        if not selection.is_valid:
            return
        self.region_selected.emit(selection)
        if self._annotations is not None:
            self._annotations.set_mode(InteractionMode.VIEW)

    # 拖放：从符号面板拖进来时落一个图钉。

    def dragEnterEvent(self, event) -> None:  # noqa: ANN001, N802
        if event.mimeData().hasFormat(SYMBOL_MIME_TYPE):
            event.acceptProposedAction()
            return
        super().dragEnterEvent(event)

    def dragMoveEvent(self, event) -> None:  # noqa: ANN001, N802
        if event.mimeData().hasFormat(SYMBOL_MIME_TYPE):
            event.acceptProposedAction()
            return
        super().dragMoveEvent(event)

    def dropEvent(self, event) -> None:  # noqa: ANN001, N802
        if not event.mimeData().hasFormat(SYMBOL_MIME_TYPE) or self._annotations is None:
            super().dropEvent(event)
            return
        key = bytes(event.mimeData().data(SYMBOL_MIME_TYPE)).decode("utf-8")
        if key and self._annotations.add_pin(key, screen=event.position()) is not None:
            event.acceptProposedAction()
            return
        super().dropEvent(event)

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
        try:
            painter.fillRect(self.rect(), _BACKGROUND)
            if self._scale <= 0:
                return
            if not self._items and (self._annotations is None or self._annotations.document.is_empty):
                return
            if self._interacting:
                # 拖动和连续缩放期间只求跟手：不抗锯齿、粗抽稀、不画文字。
                # 圆点跟随「显示塔位」，关掉开关时拖动也不能把点画回来。
                self._paint_scene(painter, fast=True, with_labels=False, with_points=self._show_points)
                return
            pixmap = self._still_pixmap()
            if pixmap is not None:
                painter.drawPixmap(0, 0, pixmap)
                # 框选矩形不参与位图缓存：它每帧都在变，缓存会让虚线拖不动。
                if self._annotations is not None:
                    self._annotations.paint_selection_overlay(painter)
                return
            self._paint_scene(
                painter,
                fast=False,
                with_labels=self._show_labels,
                with_points=self._show_points,
            )
            if self._annotations is not None:
                self._annotations.paint_selection_overlay(painter)
        finally:
            # 必须无条件结束：绘制中途抛异常时，未结束的 painter 会让 Qt
            # 报「active painter」并连带销毁绘图设备，症状比原始错误更难查。
            painter.end()

    def _paint_scene(
        self,
        painter: QPainter,
        *,
        fast: bool,
        with_labels: bool,
        with_points: bool | None = None,
    ) -> None:
        """
        画一幅完整画面。``fast`` 为真时降低画质换帧率。

        ``with_points`` 默认和文字开关一致。拖动时文字先关掉，圆点单独决定。
        """
        keys: list[tuple[int, int, int]] = []
        if self._basemap and self._tiles is not None and self._scale > 0:
            painter.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform, not fast)
            keys = self._visible_tiles()
            if not fast:
                self._tiles.prefetch(keys)
            self._tiles.paint(painter, self._view_transform(), keys)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing, not fast)
        bucket, bucket_scale = self._bucket()
        visible = self._visible_world_rect()
        selected = self._by_id.get(self._selected_id)
        self._paint_segments(painter, bucket, bucket_scale, visible, skip=selected, fast=fast)
        show_points = with_labels if with_points is None else with_points
        if show_points:
            self._paint_points(painter, visible)
        if selected is not None:
            self._paint_selected(painter, selected, bucket, bucket_scale, visible, fast=fast)
        if with_labels:
            self._paint_labels(painter, visible)
        if self._annotations is not None:
            # 标注画在要素之上，图标不能被线路压住。交互期也用完整精度：
            # 拖动图标时它必须跟手，缩略画法会让光标和图钉错开。
            self._annotations.paint(painter, scale_hint=_annotation_scale(self.width(), self.height()))
        if self._basemap and self._tiles is not None:
            self._paint_tile_overlay(painter, keys)

    def _still_pixmap(self) -> QPixmap | None:
        """
        静止画面的位图缓存。

        视野不变时重绘（窗口露出、鼠标移过、被其它窗口遮挡后恢复）直接贴图，
        不再重算描边。视野、尺寸或标注开关变化时缓存自动失效。

        框选 / 量距 / 画线草稿进行中不使用缓存：叠层每帧都在变，贴旧图会卡住。
        """
        if self._annotations is not None and (
            self._annotations.is_selecting or self._annotations.is_transient_drawing
        ):
            return None
        if self._cache is not None and self._cache_valid():
            return self._cache
        size = self.size()
        if size.width() <= 0 or size.height() <= 0:
            return None
        pixmap = QPixmap(size)
        pixmap.fill(_BACKGROUND)
        painter = QPainter(pixmap)
        self._paint_scene(
            painter,
            fast=False,
            with_labels=self._show_labels,
            with_points=self._show_points,
        )
        painter.end()
        self._cache = pixmap
        self._cache_view = self._view_key()
        self._cache_size = (size.width(), size.height())
        self._cache_selection = self._selected_id
        self._cache_labels = self._show_labels
        self._cache_name_keys = self._name_visibility.keys()
        self._cache_points = self._show_points
        self._cache_line_keys = self._visible_line_keys
        self._cache_symbol_sizes = self._symbol_size_key()
        return self._cache

    def _cache_valid(self) -> bool:
        """缓存是否仍对应当前视野、尺寸、选中项和标注开关。"""
        return (
            self._cache is not None
            and self._cache_view == self._view_key()
            and self._cache_size == (self.width(), self.height())
            and self._cache_selection == self._selected_id
            and self._cache_labels == self._show_labels
            and self._cache_name_keys == self._name_visibility.keys()
            and self._cache_points == self._show_points
            and self._cache_line_keys == self._visible_line_keys
            and self._cache_symbol_sizes == self._symbol_size_key()
        )

    def _symbol_size_key(self) -> tuple[tuple[str, int], ...]:
        """当前图钉符号边长。图例改尺寸后旧缓存不能再贴。"""
        if self._annotations is None or self._annotations._library is None:
            return ()
        library = self._annotations._library
        keys = sorted({pin.symbol_key for pin in self._annotations.document.pins})
        return tuple((key, library.fallback(key).size_px) for key in keys)

    def invalidate_symbol_cache(self) -> None:
        """符号名称、图标或尺寸变了，丢掉静止位图并重画。"""
        self._invalidate_cache()
        self.update()

    def _view_key(self) -> tuple[float, float, float, float, bool]:
        """视野缓存键：中心、比例、旋转和底图开关。瓦片到达时另外丢掉缓存。"""
        return (self._center_x, self._center_y, self._scale, self._camera.rotation, self._basemap)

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

    def contextMenuEvent(self, event: QContextMenuEvent) -> None:  # noqa: N802
        """右键手绘线：改颜色线宽、关闭长度、删除。画线过程中的右键仍交给标注层结束。"""
        if self._annotations is None or not self._annotations.tools_enabled:
            super().contextMenuEvent(event)
            return
        if self._annotations.mode not in {InteractionMode.VIEW, InteractionMode.SELECT, InteractionMode.PLACE_PIN}:
            super().contextMenuEvent(event)
            return
        hit = self._annotations.hit_test(QPointF(event.pos()))
        pin = self._annotations.document.find_pin(hit) if hit else None
        if pin is not None:
            self._annotations.select(pin.id)
            menu = QMenu(self)
            menu.addAction("删除设施", lambda pin_id=pin.id: self._annotations.remove_pin(pin_id) if self._annotations else None)
            menu.exec(event.globalPos())
            return
        line = self._annotations.document.find_line(hit) if hit else None
        if line is None:
            super().contextMenuEvent(event)
            return
        self._annotations.select(line.id)
        menu = QMenu(self)
        menu.addAction("编辑线条样式…", lambda: self._edit_annotation_line(line.id))
        if line.show_length:
            menu.addAction("关闭长度标注", lambda: self._set_annotation_line_length(line.id, False))
        else:
            menu.addAction("显示长度标注", lambda: self._set_annotation_line_length(line.id, True))
        menu.addAction("删除折线", lambda: self._annotations.remove_annotation(line.id) if self._annotations else None)
        menu.exec(event.globalPos())

    def selected_annotation_line_id(self) -> str:
        """当前选中的手绘折线 id。选中的是图钉或没有选中时返回空串。"""
        if self._annotations is None:
            return ""
        line = self._annotations.document.find_line(self._annotations.selected_id)
        return "" if line is None else line.id

    def edit_selected_annotation_line(self) -> None:
        """工具条入口：改当前选中手绘线的颜色、线宽和长度标注。"""
        line_id = self.selected_annotation_line_id()
        if line_id:
            self._edit_annotation_line(line_id)

    def _edit_annotation_line(self, line_id: str) -> None:
        """弹出对话框，改手绘线的颜色、线宽和长度开关。"""
        if self._annotations is None or not self._annotations.tools_enabled:
            return
        line = self._annotations.document.find_line(line_id)
        if line is None:
            return
        style = LineStyle(line.id, "手绘线", line.color, line.width_px)
        dialog = LineStyleDialog(self, style, show_length=line.show_length)
        if dialog.exec() != QDialog.DialogCode.Accepted:
            return
        color, width = dialog.values()
        show_length = dialog.show_length()
        updated = LineAnnotation(
            id=line.id,
            vertices=line.vertices,
            label=line.label,
            color=color,
            width_px=width,
            show_length=line.show_length if show_length is None else show_length,
            curve=line.curve,
        )
        self._annotations.replace_line(updated)

    def _set_annotation_line_length(self, line_id: str, visible: bool) -> None:
        """打开或关掉一条手绘线的长度文字。"""
        if self._annotations is None:
            return
        line = self._annotations.document.find_line(line_id)
        if line is None or line.show_length == visible:
            return
        self._annotations.replace_line(
            LineAnnotation(
                id=line.id,
                vertices=line.vertices,
                label=line.label,
                color=line.color,
                width_px=line.width_px,
                show_length=visible,
                curve=line.curve,
            )
        )

    def mousePressEvent(self, event) -> None:  # noqa: ANN001, N802
        if event.button() == Qt.MouseButton.RightButton:
            if self._annotations is not None and self._annotations.handle_right_click(event.position()):
                event.accept()
                return
        if event.button() == Qt.MouseButton.LeftButton:
            if self._annotations is not None and self._annotations.handle_press(event.position()):
                # 标注层接手了这次按下（点中图钉或处于框选模式），不平移地图。
                event.accept()
                return
            self._panning = True
            self._moved = False
            self._press = event.position()
            self.setCursor(Qt.CursorShape.ClosedHandCursor)
        super().mousePressEvent(event)

    def mouseMoveEvent(self, event) -> None:  # noqa: ANN001, N802
        if self._annotations is not None and self._annotations.handle_move(event.position()):
            event.accept()
            return
        if self._panning and self._scale > 0:
            pos = event.position()
            delta = pos - self._press
            if abs(delta.x()) + abs(delta.y()) > 3:
                self._moved = True
                self._begin_interaction()
            self._press = pos
            self._camera.pan_pixels(delta.x(), delta.y())
            if self._flatten:
                self._camera.set_rotation(self._corridor_rotation)
            self._needs_fit = False
            self._invalidate_cache()
            self.update()
        super().mouseMoveEvent(event)

    def mouseReleaseEvent(self, event) -> None:  # noqa: ANN001, N802
        if event.button() == Qt.MouseButton.LeftButton and self._annotations is not None:
            if self._annotations.handle_release(event.position()):
                event.accept()
                return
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
            if self._annotations is not None and self._annotations.handle_double_click(event.position()):
                event.accept()
                return
            pos = event.position()
            feature_id = self._pick(pos.x(), pos.y())
            if feature_id:
                self.focus_feature(feature_id)
                self.feature_selected.emit(feature_id)
        super().mouseDoubleClickEvent(event)

    def keyPressEvent(self, event) -> None:  # noqa: ANN001, N802
        if self._annotations is not None and self._annotations.handle_key(int(event.key())):
            event.accept()
            return
        super().keyPressEvent(event)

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
        current_pen_key = None
        for item in self._items:
            if item is skip or not item.parts or not self._object_visible(item):
                continue
            pen_key = (item.color.rgba(), item.line_width)
            if pen_key != current_pen_key:
                painter.setPen(self._pen(item.color, item.line_width, selected=False))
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
        if not item.parts or not self._object_visible(item):
            return
        painter.save()
        painter.setTransform(self._view_transform())
        painter.setBrush(Qt.BrushStyle.NoBrush)
        painter.setPen(self._pen(_SELECTED, item.line_width, selected=True))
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
        # 塔号先占格子。地名和线路名后画，避免勾上塔号后仍被别的名字挤掉。
        ordered = sorted(
            self._items,
            key=lambda item: 0 if item.points and not item.parts else 1,
        )
        for item in ordered:
            if drawn >= _LABEL_LIMIT:
                break
            anchor = item.label_anchor
            if anchor is None or not item.name or not _bounds_visible(item.bounds, visible):
                continue
            # 塔基是小闭合环，名字写成「塔基_12」。逐个标出来会铺满走廊。
            if item.name.startswith("塔基"):
                continue
            if not self._object_visible(item):
                continue
            point_only = bool(item.points) and not item.parts
            if not self._name_visibility.item_name_visible(
                feature_id=item.feature_id,
                folder=item.folder,
                point_only=point_only,
            ):
                continue
            screen = self._world_to_screen(anchor.x(), anchor.y())
            if not _on_screen(screen, self.rect()):
                continue
            cell_w = 48 if point_only else _LABEL_CELL_W
            cell_h = 14 if point_only else _LABEL_CELL_H
            cell = (_grid_index(screen.x(), cell_w), _grid_index(screen.y(), cell_h))
            if cell in occupied and item.feature_id != self._selected_id:
                continue
            occupied.add(cell)
            _draw_label(painter, item.name, screen)
            drawn += 1
        painter.restore()

    # --------------------------------------------------------- 坐标与视图

    def _rebuild(self, document: MapDocument) -> None:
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
            color, width = self._feature_color(feature, self._folder_colors[key])
            item = _Item(feature, color, self._projector, line_width=width)
            if item.bounds is None:
                continue
            self._items.append(item)
            self._by_id[feature.id] = item
        self._apply_line_style_overrides()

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
            return self._annotation_bounds()
        return min_x, min_y, max_x, max_y

    def _annotation_bounds(self) -> tuple[float, float, float, float] | None:
        """项目对象为空时，用标注的经纬度撑开视野。"""
        if self._annotations is None:
            return None
        min_x = min_y = max_x = max_y = None
        document = self._annotations.document
        points: list[tuple[float, float]] = [(pin.lon, pin.lat) for pin in document.pins]
        for line in document.lines:
            points.extend(line.vertices)
        for lon, lat in points:
            x, y = self._projector.project_one(lon, lat)
            min_x, min_y, max_x, max_y = _merge_point(min_x, min_y, max_x, max_y, x, y)
        if min_x is None or min_y is None or max_x is None or max_y is None:
            return None
        return min_x, min_y, max_x, max_y

    def _fit_bounds(self, bounds: tuple[float, float, float, float]) -> None:
        width = self.width()
        height = self.height()
        if width < 20 or height < 20:
            self._needs_fit = True
            return
        self._camera.fit(bounds, width, height, 36.0)
        self._fit_scale = self._scale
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
        self._camera.recenter_on(world_x, world_y, sx, sy, self.width(), self.height())
        self._needs_fit = False
        self._invalidate_cache()
        self.update()

    def _bucket(self) -> tuple[int, float]:
        """当前缩放落在哪一档，以及该档的代表比例。档位内抽稀结果可复用。"""
        index = int(round(math.log(max(self._scale, 1e-12)) / math.log(_BUCKET_RATIO)))
        return index, _BUCKET_RATIO**index

    def _visible_world_rect(self) -> tuple[float, float, float, float]:
        """视口四角在墨卡托平面上的外接矩形。旋转后会比视口略大，裁剪不会漏画。"""
        return self._camera.visible_bounds(self.width(), self.height())

    def _visible_tiles(self) -> list[tuple[int, int, int]]:
        """当前视口需要的瓦片。拖动时也用它贴缓存，但只有停下来才去下载。"""
        gcj_grid = False
        if self._tiles is not None:
            gcj_grid = self._tiles.source.grid.needs_correction
        return covering_tiles(
            self._visible_world_rect(),
            zoom_for_scale(self._scale),
            gcj_grid=gcj_grid,
        )

    def _view_transform(self) -> QTransform:
        """世界坐标 → 屏幕。最后一次调用最先作用到点上，所以先平移到中心，再旋转、翻转 y。"""
        transform = QTransform()
        transform.translate(self.width() / 2, self.height() / 2)
        transform.scale(self._scale, -self._scale)
        transform.rotate(math.degrees(self._camera.rotation))
        transform.translate(-self._center_x, -self._center_y)
        return transform

    def _screen_to_world(self, sx: float, sy: float) -> tuple[float, float]:
        return self._camera.screen_to_world(sx, sy, self.width(), self.height())

    def _world_to_screen(self, x: float, y: float) -> QPointF:
        sx, sy = self._camera.world_to_screen(x, y, self.width(), self.height())
        return QPointF(sx, sy)

    def _paint_tile_overlay(self, painter: QPainter, keys: list[tuple[int, int, int]]) -> None:
        """影像来源，以及整屏都没取到瓦片时的一句说明。写在屏幕坐标上，不跟着地图转。"""
        if self._tiles is None:
            return
        painter.save()
        painter.resetTransform()
        painter.setFont(self._font)
        text = "卫星影像加载失败，仅显示线路" if self._tiles.unavailable(keys) else self._tiles.attribution
        origin = QPointF(8, self.height() - 8)
        painter.setPen(_HALO)
        for dx, dy in ((-1, 0), (1, 0), (0, -1), (0, 1)):
            painter.drawText(origin + QPointF(dx, dy), text)
        painter.setPen(_LABEL)
        painter.drawText(origin, text)
        painter.restore()

    def _pen(self, color: QColor, width: float, *, selected: bool) -> QPen:
        """线宽固定为屏幕像素，缩放时不会跟着变粗。同色同宽的笔缓存复用。"""
        key = (color.rgba(), round(width, 2), selected)
        pen = self._pens.get(key)
        if pen is not None:
            return pen
        pen = QPen(_SELECTED if selected else color)
        pen.setCosmetic(True)
        pen.setWidthF(max(width, _DEFAULT_LINE_WIDTH) + 1.2 if selected else width)
        self._pens[key] = pen
        return pen

    # ------------------------------------------------------------- 命中测试

    def _pick(self, sx: float, sy: float) -> str:
        """
        找光标附近的最近地物。

        点标记优先：塔位点常常正好压在线上（L回_04 就在 L回 的顶点上），
        按几何距离比较会先命中整条线，用户点不到那个点。
        """
        point_id, point_distance = self._pick_point(sx, sy)
        if point_id:
            return point_id
        return self._pick_segment(sx, sy, minimum=point_distance)

    def _pick_point(self, sx: float, sy: float) -> tuple[str, float]:
        """最近的点标记。没有命中时返回空串和最小命中阈值。"""
        best_id = ""
        best_distance = _HIT_PIXELS
        for item in self._items:
            if not item.points or item.bounds is None:
                continue
            for point in item.points:
                screen = self._world_to_screen(point.x(), point.y())
                distance = math.hypot(screen.x() - sx, screen.y() - sy)
                if distance < best_distance:
                    best_distance = distance
                    best_id = item.feature_id
        return best_id, best_distance

    def _pick_segment(self, sx: float, sy: float, *, minimum: float) -> str:
        """最近的一段线。只有比已命中的点更近才换，保证点优先。"""
        bucket, bucket_scale = self._bucket()
        visible = self._visible_world_rect()
        best_id = ""
        best_distance = minimum
        for item in self._items:
            if item.bounds is None or not self._object_visible(item) or not _bounds_visible(item.bounds, visible):
                continue
            screen_bounds = self._screen_bounds(item.bounds)
            if (
                sx < screen_bounds[0] - _HIT_PIXELS
                or sx > screen_bounds[2] + _HIT_PIXELS
                or sy < screen_bounds[1] - _HIT_PIXELS
                or sy > screen_bounds[3] + _HIT_PIXELS
            ):
                continue
            for part in item.parts:
                distance = self._segment_distance(part.polygon(bucket, bucket_scale), part.closed, sx, sy)
                if distance < best_distance:
                    best_distance = distance
                    best_id = item.feature_id
        return best_id

    def _screen_bounds(self, bounds: tuple[float, float, float, float]) -> tuple[float, float, float, float]:
        """世界范围换成屏幕范围。旋转后取四个角的外接框。"""
        left, bottom, right, top = bounds
        width, height = self.width(), self.height()
        corners = (
            self._camera.world_to_screen(left, bottom, width, height),
            self._camera.world_to_screen(right, bottom, width, height),
            self._camera.world_to_screen(left, top, width, height),
            self._camera.world_to_screen(right, top, width, height),
        )
        xs = [point[0] for point in corners]
        ys = [point[1] for point in corners]
        return min(xs), min(ys), max(xs), max(ys)

    def _segment_distance(self, poly: QPolygonF, closed: bool, sx: float, sy: float) -> float:
        """折线到光标的最近屏幕距离。超出阈值的段直接跳过，不参与开方。"""
        count = poly.count()
        if count < 2:
            return math.inf
        best = math.inf
        prev = self._world_to_screen(poly.at(0).x(), poly.at(0).y())
        prev_x, prev_y = prev.x(), prev.y()
        limit_sq = _HIT_PIXELS * _HIT_PIXELS
        for index in range(1, count + (1 if closed else 0)):
            point = poly.at(index % count)
            current = self._world_to_screen(point.x(), point.y())
            cur_x, cur_y = current.x(), current.y()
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


def _on_screen(point: QPointF, rect, margin: float = _SCREEN_MARGIN) -> bool:  # noqa: ANN001
    """
    屏幕坐标是否落在视口内（含一点余量）。

    不能写成 ``rect().contains(int(x), int(y))``：视图被缩放到极点时
    ``x`` 可能是 1e12，``int()`` 转换会抛 ``OverflowError``，
    而这个函数在 ``paintEvent`` 里被调用，异常直接让整个窗口崩掉。
    这里全程用浮点比较，非有限值一律当作不可见。
    """
    if not (math.isfinite(point.x()) and math.isfinite(point.y())):
        return False
    left = rect.left() - margin
    top = rect.top() - margin
    right = rect.right() + margin
    bottom = rect.bottom() + margin
    return left <= point.x() <= right and top <= point.y() <= bottom


def _grid_index(value: float, size: int) -> int:
    """屏幕像素坐标落到的避让格子序号。超大值先夹到安全区间，避免整数溢出。"""
    clamped = min(max(value, -_SCREEN_CLAMP), _SCREEN_CLAMP)
    return int(clamped) // size


def _merge_point(min_x, min_y, max_x, max_y, x: float, y: float):  # noqa: ANN001
    """把一个点并进外接矩形。首次调用时四个值都为 ``None``。"""
    if min_x is None:
        return x, y, x, y
    return min(min_x, x), min(min_y, y), max(max_x, x), max(max_y, y)


def _unproject(projector: WebMercatorProjector, x: float, y: float) -> tuple[float, float]:
    """墨卡托米 → ``(经度, 纬度)``。标注落点时用。"""
    lons, lats = mercator_to_lonlat(x, y)
    return float(lons[0]), float(lats[0])


def _annotation_scale(width: int, height: int) -> float:
    """
    画布上图标的放大系数。

    与导出图用同一套基准（短边 1200），保证"屏幕上看到的比例 = 导出图的比列"。
    上限 1.6：画布通常比导出图小，放太大图标会挤成一团。
    """
    short_side = min(width, height)
    return max(1.0, min(short_side / 1200.0, 1.6))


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
