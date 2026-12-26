"""框选预览的图面。

底图是一张图。线路、河流道路、市县乡镇是事实对象，位置不能拖。
图名、说明、图例可以拖。项目部等图标从格子里拖到图上，文字可以另加。
滚轮缩放；左键拖空白处、中键拖、或按住空格再拖均可平移；双击空白回到整图。
线路名称默认不抢平移，按住 Alt 再拖才能挪开。
"""

from __future__ import annotations

import math
from dataclasses import replace

from PySide6.QtCore import QPoint, QPointF, QRectF, QSizeF, Qt, Signal
from PySide6.QtGui import (
    QColor,
    QFont,
    QIcon,
    QImage,
    QKeyEvent,
    QMouseEvent,
    QPainter,
    QPainterPath,
    QPen,
    QPixmap,
    QTransform,
    QWheelEvent,
)
from PySide6.QtWidgets import (
    QColorDialog,
    QCheckBox,
    QDialog,
    QDialogButtonBox,
    QFontComboBox,
    QFormLayout,
    QGraphicsItem,
    QMenu,
    QPlainTextEdit,
    QSpinBox,
    QGraphicsPixmapItem,
    QGraphicsScene,
    QGraphicsView,
    QHBoxLayout,
    QLabel,
    QPushButton,
    QSizePolicy,
    QWidget,
)

from fx.features.map.application.api import covering_tiles, zoom_for_scale
from fx.features.map.drawing.tile_sources import TileSource
from fx.features.map.presentation.widgets.tile_layer import XyzTileLayer
from fx.features.map.presentation.drawing import (
    _legend_geom,
    _note_layout,
    _paint_sheet_border,
    _title_layout,
    clip_polyline_to_bounds,
    default_note_origin,
    default_title_origin,
    fit_legend_inside_sheet,
    fit_note_beside_legend,
    fit_note_inside_sheet,
    paint_legend_block,
    paint_note_block,
    paint_title_block,
)
from fx.features.map.presentation.drawing import NameVisibility
from fx.features.map.presentation.drawing import (
    LEGEND_CELLS,
    LEGEND_COLUMNS,
    MARKER_SIZE,
    LegendCell,
    LineStyle,
    PlacedText,
    SheetEdits,
    SheetFacts,
    TextStyle,
    cell_identity,
    clone_legend_cells,
    decode_legend_cells,
    default_legend_label,
    default_line_styles,
    canonical_marker_kind,
    default_visible_line_keys,
    encode_legend_cells,
    legend_cells_for_sheet,
    legend_includes_north,
    marker_color,
    normalize_visible_line_keys,
    normalize_visible_place_keys,
    resolved_line_styles,
)
from fx.features.map.drawing.annotation_painter import draw_north_arrow, north_arrow_padding
from fx.features.map.presentation.export_prefs import MapExportPreviewPrefs
from fx.features.map.application.api import LineAnnotation
from fx.features.map.presentation.widgets.sheet_preview_items import (
    AnnotationLineItem,
    FactClipItem,
    FactLabelItem,
    FactLineItem,
    FreeTextItem,
    PlaceMarkItem,
    UserMarkerItem,
)
from fx.features.map.presentation.widgets.legend_edit_dialogs import AddLegendCellDialog, LegendSymbolDialog
from fx.features.map.presentation.widgets.line_style_dialog import LineStyleDialog
from fx.features.map.presentation.widgets.sheet_preview_undo import (
    AddLegendCellCommand,
    AddMarkerCommand,
    AddTextCommand,
    EditTextCommand,
    LegendCellsCommand,
    LegendSymbolCommand,
    LineStyleCommand,
    MoveItemsCommand,
    RemoveItemsCommand,
    SheetPreviewUndo,
)

_CANVAS_BACKGROUND = QColor("#ffffff")
_NOTE_COLOR = QColor("#5c6560")
_ZOOM_STEP = 1.15
_MIN_ZOOM_FACTOR = 0.5
_MAX_ZOOM_FACTOR = 8.0
_FONT = "Microsoft YaHei"
_PAN_SCENE_MARGIN = 4.0
"""场景比图幅四周各扩这么多倍。图幅高度还没超出窗口时，上下拖也不会被 Qt 居中拽回去。"""


def _context_menu_global_pos(event) -> QPoint:  # noqa: ANN001
    """取出右键菜单的屏幕坐标。``QContextMenuEvent`` 提供的是 ``globalPos``。"""
    getter = getattr(event, "globalPos", None)
    if callable(getter):
        return getter()
    return event.globalPosition().toPoint()


class _SheetLayer(QGraphicsItem):
    """可以拖动的图面块。布局代码摆放时不算用户移动。"""

    def __init__(self) -> None:
        super().__init__()
        self._size = QSizeF(8, 8)
        self._user_moved = False
        self._suppress = False
        self.setFlags(
            QGraphicsItem.GraphicsItemFlag.ItemIsMovable
            | QGraphicsItem.GraphicsItemFlag.ItemIsSelectable
            | QGraphicsItem.GraphicsItemFlag.ItemSendsGeometryChanges
        )
        self.setCursor(Qt.CursorShape.SizeAllCursor)
        self.setZValue(2)
        self.setToolTip("拖动可调整位置")

    def boundingRect(self) -> QRectF:  # noqa: N802
        return QRectF(-6, -6, self._size.width() + 12, self._size.height() + 12)

    def content_width(self) -> float:
        """图层内容宽度，不含选中框外扩。"""
        return float(self._size.width())

    def content_height(self) -> float:
        """图层内容高度，不含选中框外扩。"""
        return float(self._size.height())

    def place(self, pos: QPointF) -> None:
        """摆到默认或恢复后的位置，不记成用户拖动。"""
        self._suppress = True
        self.setPos(pos)
        self._suppress = False

    def mark_moved(self) -> None:
        """按比例恢复到新图幅后，仍然算用户摆过。"""
        self._user_moved = True

    @property
    def user_moved(self) -> bool:
        return self._user_moved

    def fraction(self, sheet_width: int, sheet_height: int) -> tuple[float, float] | None:
        """左上角相对图幅的比例。没拖过时返回 ``None``，保存时用默认位置。"""
        if not self._user_moved or sheet_width <= 0 or sheet_height <= 0 or not self.isVisible():
            return None
        return (self.pos().x() / sheet_width, self.pos().y() / sheet_height)

    def itemChange(self, change, value):  # noqa: ANN001, N802
        if change == QGraphicsItem.GraphicsItemChange.ItemPositionHasChanged and not self._suppress:
            self._user_moved = True
        return super().itemChange(change, value)

    def _paint_selection(self, painter: QPainter) -> None:
        if not self.isSelected():
            return
        painter.setPen(QPen(QColor("#2a6faf"), 1.0, Qt.PenStyle.DashLine))
        painter.setBrush(Qt.BrushStyle.NoBrush)
        painter.drawRect(QRectF(0, 0, self._size.width(), self._size.height()))


class _TitleLayer(_SheetLayer):
    """上边图名。字距和下划线与导出图相同。"""

    def __init__(self) -> None:
        super().__init__()
        self._text = ""
        self._font = _FONT
        self._sheet_width = 960

    def set_content(self, text: str, font_family: str, sheet_width: int) -> None:
        self._text = text.strip()
        self._font = font_family
        self._sheet_width = sheet_width
        self.prepareGeometryChange()
        if self._text:
            _font, _metrics, _chars, _widths, _gap, _size, text_width, block_h = _title_layout(
                self._text,
                font_family,
                sheet_width,
            )
            self._size = QSizeF(text_width, block_h)
        else:
            self._size = QSizeF(1, 1)
        self.update()

    def paint(self, painter: QPainter, _option, _widget=None) -> None:  # noqa: ANN001, N802
        paint_title_block(painter, self._text, self._font, self._sheet_width)
        self._paint_selection(painter)


class _NoteLayer(_SheetLayer):
    """左下角说明。小标题和正文绑在同一层，一起拖；左右边可以拉开。"""

    _EDGE = 8.0
    _MIN_WIDTH = 80.0

    def __init__(self) -> None:
        super().__init__()
        self._heading = ""
        self._body = ""
        self._font = _FONT
        self._sheet_width = 960
        self._heading_px = 0
        self._body_px = 0
        self._sheet_height = 0
        self._inset = 28.0
        self._wrap_width = 0.0
        self._resize_edge = ""
        self._resize_origin = QPointF()
        self._resize_width = 0.0
        self._resize_left = 0.0
        self.setAcceptHoverEvents(True)
        self.setToolTip("工程简要说明。拖动可调整位置，左右边可拉开宽度，字号在右侧出图参数里改。")

    def wrap_width(self) -> float:
        """用户拉开后的宽度。没拉过时是 0。"""
        return self._wrap_width

    def set_wrap_width(self, width: float) -> None:
        """恢复上次拉开的宽度。"""
        self._wrap_width = max(0.0, float(width))

    def reflow(self) -> None:
        """按当前标题、正文和折行宽度重算包围盒。"""
        self.set_content(
            self._heading,
            self._body,
            self._font,
            self._sheet_width,
            heading_px=self._heading_px,
            body_px=self._body_px,
            sheet_height=self._sheet_height,
            inset=self._inset,
        )

    def set_content(
        self,
        heading: str,
        body: str,
        font_family: str,
        sheet_width: int,
        *,
        heading_px: int = 0,
        body_px: int = 0,
        sheet_height: int = 0,
        inset: float | None = None,
    ) -> None:
        self._heading = heading.strip()
        self._body = body.strip()
        self._font = font_family
        self._sheet_width = sheet_width
        self._heading_px = heading_px
        self._body_px = body_px
        self._sheet_height = sheet_height
        self._inset = 28.0 if inset is None else max(0.0, float(inset))
        self.prepareGeometryChange()
        _heading_font, _body_font, _lines, _heading_height, box_width, box_height = _note_layout(
            self._heading,
            self._body,
            font_family,
            sheet_width,
            heading_px=heading_px,
            body_px=body_px,
            sheet_height=sheet_height,
            box_width=self._wrap_width,
            inset=self._inset,
        )
        self._size = QSizeF(box_width, max(box_height, 1.0))
        self.update()

    def paint(self, painter: QPainter, _option, _widget=None) -> None:  # noqa: ANN001, N802
        paint_note_block(
            painter,
            self._heading,
            self._body,
            self._font,
            self._sheet_width,
            heading_px=self._heading_px,
            body_px=self._body_px,
            sheet_height=self._sheet_height,
            box_width=self._wrap_width,
        )
        self._paint_selection(painter)

    def _edge_at(self, pos: QPointF) -> str:
        if pos.x() <= self._EDGE:
            return "left"
        if pos.x() >= self._size.width() - self._EDGE:
            return "right"
        return ""

    def hoverMoveEvent(self, event) -> None:  # noqa: ANN001, N802
        edge = self._edge_at(event.pos())
        self.setCursor(
            Qt.CursorShape.SizeHorCursor if edge else Qt.CursorShape.SizeAllCursor
        )
        super().hoverMoveEvent(event)

    def mousePressEvent(self, event) -> None:  # noqa: ANN001, N802
        if event.button() == Qt.MouseButton.LeftButton:
            edge = self._edge_at(event.pos())
            if edge:
                self._resize_edge = edge
                self._resize_origin = event.scenePos()
                self._resize_width = self._size.width()
                self._resize_left = self.pos().x()
                event.accept()
                return
        super().mousePressEvent(event)

    def mouseMoveEvent(self, event) -> None:  # noqa: ANN001, N802
        if not self._resize_edge:
            super().mouseMoveEvent(event)
            return
        delta = event.scenePos().x() - self._resize_origin.x()
        if self._resize_edge == "right":
            width = max(self._MIN_WIDTH, self._resize_width + delta)
            left = self._resize_left
        else:
            width = max(self._MIN_WIDTH, self._resize_width - delta)
            left = self._resize_left + (self._resize_width - width)
        self._wrap_width = width
        self._user_moved = True
        self.set_content(
            self._heading,
            self._body,
            self._font,
            self._sheet_width,
            heading_px=self._heading_px,
            body_px=self._body_px,
            sheet_height=self._sheet_height,
        )
        self.setPos(left, self.pos().y())
        event.accept()

    def mouseReleaseEvent(self, event) -> None:  # noqa: ANN001, N802
        self._resize_edge = ""
        super().mouseReleaseEvent(event)


class _NorthArrowLayer(_SheetLayer):
    """图幅指北针。默认右上角，可拖；仅当图例含指北针项时显示。"""

    def __init__(self) -> None:
        super().__init__()
        self._size_px = 56.0
        self._rotation = 0.0
        self.setZValue(5)
        self.setToolTip("指北针：拖动改位置，朝向随地图旋转；从图例删除「指北针」项可隐藏。")

    def set_rotation(self, radians: float) -> None:
        """地图逆时针旋转角。"""
        self._rotation = float(radians)
        self.update()

    def set_size(self, size_px: float) -> None:
        """外接圆直径。"""
        self.prepareGeometryChange()
        self._size_px = max(24.0, size_px)
        self._size = QSizeF(self._size_px, self._size_px)
        self.update()

    def boundingRect(self) -> QRectF:  # noqa: N802
        """圆外的 ``N`` 会随朝向转到任意一侧，命中范围要把这一圈算进去。"""
        pad = north_arrow_padding(self._size_px) + 6
        return QRectF(-pad, -pad, self._size_px + 2 * pad, self._size_px + 2 * pad)

    def paint(self, painter: QPainter, _option, _widget=None) -> None:  # noqa: ANN001, N802
        center = QPointF(self._size_px / 2, self._size_px / 2)
        draw_north_arrow(painter, center, size_px=self._size_px, map_rotation_rad=self._rotation)
        self._paint_selection(painter)


class _LegendLayer(_SheetLayer):
    """右下角施工图例。拖标题移动整张表；线条格双击改样式；右键增删改。"""

    def __init__(self) -> None:
        super().__init__()
        self._font = _FONT
        self._sheet_width = 960
        self._inset = 28.0
        self._cells: list[LegendCell] = clone_legend_cells()
        self._styles: dict[str, tuple[str, float]] = {}
        self._icons: dict[str, str] = {}
        self._labels: dict[str, str] = {}
        self.setToolTip(
            "拖标题可移动图例。项目部、材料站、班组可从格子拖到图上。"
            "双击线条改颜色和线宽，双击其他格子可改名称和图标。"
            "右键可添加、删除或编辑图例项。"
        )

    def set_inset(self, inset: float) -> None:
        """图例离图边的内边距。和外框说明共用同一数值。"""
        self._inset = max(0.0, float(inset))

    def set_content(self, font_family: str, sheet_width: int) -> None:
        self._font = font_family
        self._sheet_width = sheet_width
        geom = _legend_geom(sheet_width, self._cells, inset=self._inset)
        self.prepareGeometryChange()
        self._size = QSizeF(geom.box_width, geom.box_height)
        self.update()

    def set_cells(self, cells: list[LegendCell] | tuple[LegendCell, ...]) -> None:
        """换上当前图例表，并按新行数改包围盒。"""
        self._cells = list(cells)
        geom = _legend_geom(self._sheet_width, self._cells, inset=self._inset)
        self.prepareGeometryChange()
        self._size = QSizeF(geom.box_width, geom.box_height)
        self.update()

    def set_styles(self, styles: dict[str, tuple[str, float]]) -> None:
        """刷新线条格上的颜色和线宽。"""
        self._styles = styles
        self.update()

    def set_icons(self, icons: dict[str, str]) -> None:
        """刷新非线条格子上的自定义图标。"""
        self._icons = icons
        self.update()

    def set_labels(self, labels: dict[str, str]) -> None:
        """刷新非线条格子上的自定义名称。"""
        self._labels = labels
        self.update()

    def hit(self, local: QPointF) -> tuple[LegendCell, bool] | None:
        """
        局部坐标落在哪一格。

        返回 ``(格子, 是否点在符号列)``。点在标题或表格外时返回 ``None``。
        """
        geom = _legend_geom(self._sheet_width, self._cells, inset=self._inset)
        if local.x() < 0 or local.y() < 0 or local.x() > geom.box_width or local.y() > geom.box_height:
            return None
        if local.y() < geom.title_height or geom.row_height <= 0 or geom.pair <= 0:
            return None
        row = int((local.y() - geom.title_height) // geom.row_height)
        column = int(local.x() // geom.pair)
        index = row * LEGEND_COLUMNS + column
        if index < 0 or index >= len(self._cells):
            return None
        in_symbol = local.x() - column * geom.pair <= geom.symbol_col
        return self._cells[index], in_symbol

    def paint(self, painter: QPainter, _option, _widget=None) -> None:  # noqa: ANN001, N802
        paint_legend_block(
            painter,
            self._font,
            _legend_geom(self._sheet_width, self._cells, inset=self._inset),
            self._styles,
            self._icons,
            self._labels,
            self._cells,
        )
        self._paint_selection(painter)


class _FrameLayer(QGraphicsItem):
    """双线边框。不接收鼠标，拖空白处时事件会穿过它。"""

    def __init__(self) -> None:
        super().__init__()
        self._size = QSizeF(1, 1)
        self.setAcceptedMouseButtons(Qt.MouseButton.NoButton)
        self.setZValue(0.5)

    def set_sheet(self, width: int, height: int) -> None:
        self.prepareGeometryChange()
        self._size = QSizeF(width, height)
        self.update()

    def boundingRect(self) -> QRectF:  # noqa: N802
        return QRectF(0, 0, self._size.width(), self._size.height())

    def shape(self) -> QPainterPath:  # noqa: N802
        """只占边框本身，图幅内部留给线路和空白处拖动。"""
        width = self._size.width()
        height = self._size.height()
        path = QPainterPath()
        if width < 40 or height < 40:
            path.addRect(self.boundingRect())
            return path
        outer = QPainterPath()
        outer.addRect(QRectF(8, 8, width - 16, height - 16))
        inner = QPainterPath()
        inner.addRect(QRectF(18, 18, width - 36, height - 36))
        return outer.subtracted(inner)

    def paint(self, painter: QPainter, _option, _widget=None) -> None:  # noqa: ANN001, N802
        _paint_sheet_border(painter, int(self._size.width()), int(self._size.height()))


class _LiveBasemapItem(QGraphicsItem):
    """放大后盖在旧底图上的高清瓦片。

    画在线路区里，不接收鼠标。瓦片按屏幕需要的级别重取，
    再顺着当前视图变换贴上去，所以不会跟着旧图一起被拉糊。
    """

    def __init__(self, canvas: ExportPreviewCanvas) -> None:
        super().__init__()
        self._canvas = canvas
        self._rect = QRectF()
        self.setAcceptedMouseButtons(Qt.MouseButton.NoButton)
        self.setZValue(0.2)

    def set_sheet(self, width: float, height: float) -> None:
        """图幅换了尺寸时，高清层跟着铺满线路所在的那一块。"""
        self.prepareGeometryChange()
        facts = self._canvas.sheet_facts()
        if facts is None:
            self._rect = QRectF(0.0, 0.0, max(width, 1.0), max(height, 1.0))
            return
        left, top, content_width, content_height = facts.content
        self._rect = QRectF(left, top, content_width, content_height)

    def boundingRect(self) -> QRectF:  # noqa: N802
        return self._rect

    def paint(self, painter: QPainter, _option, _widget=None) -> None:  # noqa: ANN001, N802
        canvas = self._canvas
        if not canvas.live_basemap_active():
            return
        keys = canvas.visible_live_tiles()
        layer = canvas.tile_layer()
        if layer is None or not keys or self._rect.isEmpty():
            return
        painter.save()
        painter.setClipRect(self._rect, Qt.ClipOperation.IntersectClip)
        painter.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform, True)
        scene = canvas.mercator_to_scene()
        layer.prefetch(keys)
        layer.paint(painter, scene, keys, combine=True)
        overlay = canvas.overlay_layer()
        if overlay is not None:
            overlay.prefetch(keys)
            overlay.paint(painter, scene, keys, combine=True)
        painter.restore()


class ExportPreviewCanvas(QGraphicsView):
    """
    预览图面。

    底图、边框、图名、说明、图例分成几层。拖图层改位置，拖空白处平移，
    滚轮以光标为中心缩放，双击空白回到整图。
    """

    edits_changed = Signal()
    """线条样式、自定义图标或默认文字样式变了。出图页用它把配置记下来。"""

    markers_changed = Signal()
    """图上设施被放下、拖动或删掉。出图页据此写回标注经纬度。"""

    annotation_line_removed = Signal(str)
    """预览里删掉一条手绘折线。携带标注 id。"""

    annotation_line_restyled = Signal(str)
    """预览里改了手绘折线的颜色、线宽或长度开关。携带标注 id。"""

    annotation_line_selection_changed = Signal()
    """图幅上手绘折线的选中状态变了。出图页工具条据此开关「线条样式」。"""

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._scene = QGraphicsScene(self)
        self.setScene(self._scene)
        self._image = QImage()
        self._note = "正在生成预览…"
        self._scale = 1.0
        self._origin = QPointF(0, 0)
        self._user_adjusted = False
        self._dragging = False
        self._last = QPointF()
        self._space_down = False
        self._title_text = ""
        self._note_heading = ""
        self._note_body = ""
        self._note_heading_px = 0
        self._note_body_px = 0
        self._sheet_inset = 28.0
        self._show_legend = True
        self._font = _FONT
        self._facts: SheetFacts | None = None
        self._legend_cells = clone_legend_cells()
        self._styles = default_line_styles(self._legend_cells)
        self._icons: dict[str, str] = {}
        self._labels: dict[str, str] = {}
        self._hidden_feature_ids: set[str] = set()
        self._hidden_label_ids: set[str] = set()
        self._visible_line_keys = normalize_visible_line_keys(
            default_visible_line_keys(self._legend_cells),
            self._legend_cells,
        )
        self._visible_place_keys = normalize_visible_place_keys(None)
        self._name_visibility = NameVisibility()
        self._remembered_north: tuple[float, float] | None = None
        #: 上次的预览视图 ``(比例, 原点x比例, 原点y比例)``。换图后尝试恢复。
        self._remembered_view: tuple[float, float, float] | None = None
        self._text_style = TextStyle()
        self._style_reference_width = 0
        self._fact_root: FactClipItem | None = None
        self._user_markers: list[UserMarkerItem] = []
        self._annotation_lines: list[AnnotationLineItem] = []
        self._annotation_line_source: list[object] = []
        self._annotation_pin_source: list[object] = []
        self._show_annotation_lengths = True
        self._suppress_line_signal = False
        self._free_texts: list[FreeTextItem] = []
        self._line_labels: list[FactLabelItem] = []
        self._line_label_overrides: dict[tuple[str, str], tuple[float, float]] = {}
        self._move_starts: dict[int, tuple[object, QPointF, bool]] = {}
        self._undo = SheetPreviewUndo(self)
        self._extract_kind = ""
        self._extract_origin = QPointF()
        self._extract_moved = False
        self._ghost: UserMarkerItem | None = None
        self._annotation_bound = False
        self._suppress_marker_signal = False
        self._session = None
        self._applying_session = False
        self.setAcceptDrops(True)
        self._scene.selectionChanged.connect(self._on_scene_selection_changed)
        self._map = QGraphicsPixmapItem()
        self._map.setAcceptedMouseButtons(Qt.MouseButton.NoButton)
        self._map.setZValue(0)
        self._basemap_source: TileSource | None = None
        self._overlay_source: TileSource | None = None
        self._baked_zoom = 0
        self._basemap_network = True
        self._tile_layer: XyzTileLayer | None = None
        self._overlay_layer: XyzTileLayer | None = None
        self._live_tiles = _LiveBasemapItem(self)
        self._live_tiles.setZValue(0.2)
        self._frame = _FrameLayer()
        self._title = _TitleLayer()
        self._note_item = _NoteLayer()
        self._legend = _LegendLayer()
        self._north = _NorthArrowLayer()
        self._north.set_size(56.0)
        self._legend.set_cells(self._shown_legend_cells())
        for item in (self._map, self._live_tiles, self._frame, self._title, self._note_item, self._legend, self._north):
            self._scene.addItem(item)
        self._title.hide()
        self._note_item.hide()
        self._legend.hide()
        self._north.hide()
        self._frame.hide()

        # 宽度仍给图面留底；高度不再写死 320，避免上下分栏时把整页最小高度抬高。
        self.setMinimumWidth(480)
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Expanding)
        self.setFrameShape(QGraphicsView.Shape.NoFrame)
        self.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.setVerticalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.setTransformationAnchor(QGraphicsView.ViewportAnchor.NoAnchor)
        self.setResizeAnchor(QGraphicsView.ViewportAnchor.NoAnchor)
        self.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        self.setRenderHint(QPainter.RenderHint.TextAntialiasing, True)
        self.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform, True)
        self.setBackgroundBrush(_CANVAS_BACKGROUND)
        self.setMouseTracking(True)
        self.setCursor(Qt.CursorShape.OpenHandCursor)
        self.setFocusPolicy(Qt.FocusPolicy.WheelFocus)

    def set_image(self, image: QImage, note: str) -> None:
        """换上新的底图。已经拖过的图名、说明、图例按比例留在新图幅上。"""
        anchors = self._moved_anchors()
        self._image = image
        self._note = note
        self._user_adjusted = False
        self._map.setPixmap(QPixmap.fromImage(image))
        pad = max(image.width(), image.height(), 1) * _PAN_SCENE_MARGIN
        self._scene.setSceneRect(QRectF(-pad, -pad, image.width() + pad * 2, image.height() + pad * 2))
        self._frame.set_sheet(image.width(), image.height())
        self._frame.show()
        self._sync_layers(anchors)
        if not self._north.user_moved and self._remembered_north is not None:
            self.restore_north_center(self._remembered_north)
        self._live_tiles.set_sheet(image.width(), image.height())
        self._fit()
        if self._remembered_view is not None:
            # 记住过视图就按上次的位置和缩放显示，免得每次重画都跳回整图。
            self.apply_view_state(self._remembered_view)
        self._refresh_live_tiles()
        self.viewport().update()

    def set_note(self, note: str) -> None:
        """只更新状态，保留上一张底图。"""
        self._note = note
        self.viewport().update()

    def has_image(self) -> bool:
        """是否已经有一张可显示的底图。"""
        return not self._image.isNull()

    def apply_chrome(
        self,
        *,
        title: str,
        note_heading: str,
        note_body: str,
        show_legend: bool,
        font_family: str = _FONT,
        note_heading_px: int = 0,
        note_body_px: int = 0,
        sheet_inset: float = 28.0,
    ) -> None:
        """改图名、说明或图例开关。只动对应的层，不重画底图。"""
        self._title_text = title
        self._note_heading = note_heading
        self._note_body = note_body
        self._note_heading_px = note_heading_px
        self._note_body_px = note_body_px
        self._sheet_inset = max(0.0, float(sheet_inset))
        self._legend.set_inset(self._sheet_inset)
        self._show_legend = show_legend
        self._font = font_family
        if self.has_image():
            self._sync_layers(self._moved_anchors())

    def set_visible_line_keys(self, keys: tuple[str, ...] | list[str] | None) -> None:
        """按勾选显示或隐藏某类线条。名称是否写出另看名称树。不必重画底图。"""
        self._visible_line_keys = normalize_visible_line_keys(keys)
        self._apply_line_visibility()
        self._refresh_legend_display()

    def set_visible_place_keys(self, keys: tuple[str, ...] | list[str] | None) -> None:
        """按勾选显示或隐藏某一级地名。不必重画底图。"""
        self._visible_place_keys = normalize_visible_place_keys(keys)
        self._apply_line_visibility()
        self._refresh_legend_display()

    def set_name_visibility(self, visibility: NameVisibility) -> None:
        """按共用名称状态显示或隐藏线路名和地名。对象本身仍在。"""
        self._name_visibility = visibility
        self._apply_line_visibility()
        self._apply_pin_labels()

    def set_show_annotation_lengths(self, visible: bool) -> None:
        """总开关手绘线旁边的里程。"""
        self._show_annotation_lengths = bool(visible)
        for item in self._annotation_lines:
            item.set_master_show_length(self._show_annotation_lengths)

    def anchor(self, kind: str) -> tuple[float, float] | None:
        """某个图层的比例位置。指北针始终返回当前中心，没拖过也按预览位置导出。"""
        item = {
            "title": self._title,
            "note": self._note_item,
            "legend": self._legend,
            "north": self._north,
        }.get(kind)
        if item is None or self._image.isNull():
            return None
        # 指北针存的是中心比例，图层 pos 是左上角。
        if kind == "north":
            if not self._north.isVisible():
                return None
            size = self._north._size_px  # noqa: SLF001
            return (
                (self._north.pos().x() + size / 2) / self._image.width(),
                (self._north.pos().y() + size / 2) / self._image.height(),
            )
        return item.fraction(self._image.width(), self._image.height())

    def note_width_ratio(self) -> float:
        """说明框拉开后的宽度比例。没拉过时是 0。"""
        if self._image.isNull() or self._image.width() <= 0:
            return 0.0
        width = self._note_item.wrap_width()
        if width <= 0:
            return 0.0
        return width / self._image.width()

    def set_map_rotation(self, radians: float) -> None:
        """预览指北针朝向（与导出 ``map_rotation`` 一致）。"""
        self._north.set_rotation(radians)

    def restore_north_center(self, center: tuple[float, float] | None) -> None:
        """把指北针摆到上次记下的中心比例。没存过或图例不含指北针时不动。"""
        if center is None or self._image.isNull() or not self._north.isVisible():
            return
        size = self._north._size_px  # noqa: SLF001
        self._north.place(
            QPointF(
                center[0] * self._image.width() - size / 2,
                center[1] * self._image.height() - size / 2,
            )
        )
        self._north.mark_moved()

    def zoom_at(self, cursor: QPointF, factor: float) -> None:
        """以 ``cursor`` 为中心缩放。光标下的图上位置保持不动。"""
        if not self.has_image():
            return
        fit = self._fit_scale()
        scale = min(max(self._scale * factor, fit * _MIN_ZOOM_FACTOR), fit * _MAX_ZOOM_FACTOR)
        if scale == self._scale:
            return
        image_x = (cursor.x() - self._origin.x()) / self._scale
        image_y = (cursor.y() - self._origin.y()) / self._scale
        self._scale = scale
        self._origin = QPointF(cursor.x() - image_x * scale, cursor.y() - image_y * scale)
        self._user_adjusted = True
        self._sync_view()

    def zoom_by(self, factor: float) -> None:
        """以视口中心缩放，供工具栏的放大、缩小按钮调用。"""
        center = QPointF(self.width() / 2.0, self.height() / 2.0)
        self.zoom_at(center, factor)

    def fit_to_window(self) -> None:
        """恢复整图显示，并允许之后随窗口尺寸重新贴合。"""
        if not self.has_image():
            return
        self._user_adjusted = False
        self._fit()

    def paintEvent(self, event) -> None:  # noqa: N802
        super().paintEvent(event)
        if not self._image.isNull():
            return
        painter = QPainter(self.viewport())
        try:
            painter.setPen(_NOTE_COLOR)
            painter.drawText(self.viewport().rect(), Qt.AlignmentFlag.AlignCenter, self._note)
        finally:
            painter.end()

    def wheelEvent(self, event: QWheelEvent) -> None:  # noqa: N802
        delta = event.angleDelta().y()
        if delta == 0 or not self.has_image():
            event.ignore()
            return
        self.zoom_at(event.position(), _ZOOM_STEP if delta > 0 else 1 / _ZOOM_STEP)
        event.accept()

    def mousePressEvent(self, event: QMouseEvent) -> None:  # noqa: N802
        if not self.has_image():
            super().mousePressEvent(event)
            return
        # 中键、空格+左键：始终平移，不被图上可拖对象抢走。
        if event.button() == Qt.MouseButton.MiddleButton or (
            event.button() == Qt.MouseButton.LeftButton and self._pan_modifier_down(event)
        ):
            self._start_pan(event.position())
            event.accept()
            return
        if event.button() == Qt.MouseButton.LeftButton:
            hit = self._legend_hit(event.position())
            if hit is not None:
                cell, in_symbol = hit
                if cell.role == "marker" and in_symbol:
                    self._extract_kind = cell.kind
                    self._extract_origin = event.position()
                    self._extract_moved = False
                    event.accept()
                    return
                if cell.role in {"line", "north"}:
                    # 指北针是图幅排版项，不能拖成线路上的设施。
                    event.accept()
                    return
            movable = self._movable_at(event.position(), allow_line_label=self._line_label_drag_allowed(event))
            if movable is not None:
                self._begin_move_tracking(event.position(), allow_line_label=True)
                super().mousePressEvent(event)
                return
            if (
                self._annotation_line_at(event.position()) is not None
                or self._selectable_content_at(event.position()) is not None
            ):
                super().mousePressEvent(event)
                return
            self._start_pan(event.position())
            event.accept()
            return
        super().mousePressEvent(event)

    def mouseMoveEvent(self, event: QMouseEvent) -> None:  # noqa: N802
        if self._extract_kind:
            if (event.position() - self._extract_origin).manhattanLength() >= 6:
                self._extract_moved = True
                self._move_ghost(event.position())
            event.accept()
            return
        if self._dragging:
            delta = event.position() - self._last
            self._origin += delta
            self._last = event.position()
            self._user_adjusted = True
            self._sync_view()
            event.accept()
            return
        super().mouseMoveEvent(event)

    def mouseReleaseEvent(self, event: QMouseEvent) -> None:  # noqa: N802
        if event.button() == Qt.MouseButton.LeftButton and self._extract_kind:
            if self._extract_moved and self._ghost is not None:
                self.place_marker(self._extract_kind, self._ghost.pos())
            self._clear_ghost()
            self._extract_kind = ""
            self._extract_moved = False
            event.accept()
            return
        if self._dragging and event.button() in (
            Qt.MouseButton.LeftButton,
            Qt.MouseButton.MiddleButton,
        ):
            self._stop_pan()
            event.accept()
            return
        super().mouseReleaseEvent(event)
        if event.button() == Qt.MouseButton.LeftButton:
            self._finish_move_tracking()
            self._fit_legend_inside_sheet(snap=True)
            self._fit_note_beside_legend(snap_bottom=True)

    def mouseDoubleClickEvent(self, event: QMouseEvent) -> None:  # noqa: N802
        if event.button() == Qt.MouseButton.LeftButton:
            hit = self._legend_hit(event.position())
            if hit is not None and hit[0].role == "line" and hit[0].style_key:
                self._edit_line_style(hit[0])
                event.accept()
                return
            if hit is not None and hit[0].role in {"marker", "place"}:
                self._extract_kind = ""
                self._clear_ghost()
                self._edit_legend_symbol(hit[0])
                event.accept()
                return
            text_item = self._text_at(event.position())
            if text_item is not None:
                self._edit_text_item(text_item)
                event.accept()
                return
            annotation_line = self._annotation_line_at(event.position())
            if annotation_line is not None:
                self._edit_annotation_line(annotation_line)
                event.accept()
                return
            if self._movable_at(event.position()) is not None:
                super().mouseDoubleClickEvent(event)
                return
            self._user_adjusted = False
            self._fit()
            event.accept()
            return
        super().mouseDoubleClickEvent(event)

    def keyPressEvent(self, event: QKeyEvent) -> None:  # noqa: N802
        """空格准备平移；Delete 删掉选中的设施或自由文字。"""
        if event.key() == Qt.Key.Key_Space and not event.isAutoRepeat():
            self._space_down = True
            if not self._dragging:
                self.setCursor(Qt.CursorShape.OpenHandCursor)
            event.accept()
            return
        if event.key() in (Qt.Key.Key_Delete, Qt.Key.Key_Backspace):
            removed_lines = [
                item.annotation_id
                for item in list(self._scene.selectedItems())
                if isinstance(item, AnnotationLineItem)
            ]
            if removed_lines:
                for line_id in removed_lines:
                    self._remove_annotation_line(line_id)
                event.accept()
                return
            payloads = [
                payload
                for item in list(self._scene.selectedItems())
                if (payload := self._serialize_deletable(item)) is not None
            ]
            if payloads:
                self._undo.push(RemoveItemsCommand(self, payloads))
                event.accept()
                return
        super().keyPressEvent(event)

    def keyReleaseEvent(self, event: QKeyEvent) -> None:  # noqa: N802
        if event.key() == Qt.Key.Key_Space and not event.isAutoRepeat():
            self._space_down = False
            if not self._dragging:
                self.setCursor(Qt.CursorShape.OpenHandCursor)
            event.accept()
            return
        super().keyReleaseEvent(event)

    def hideEvent(self, event) -> None:  # noqa: N802
        self._space_down = False
        self._stop_pan()
        super().hideEvent(event)

    def contextMenuEvent(self, event) -> None:  # noqa: N802
        """图例右键：增删改；非线条还可恢复默认图标。手绘线另开样式和长度菜单。"""
        annotation_line = self._annotation_line_at(event.pos())
        if annotation_line is not None:
            self._popup_annotation_line_menu(annotation_line, _context_menu_global_pos(event))
            event.accept()
            return
        if not self._legend.isVisible():
            super().contextMenuEvent(event)
            return
        scene = self.mapToScene(event.pos())
        local = self._legend.mapFromScene(scene)
        inside = self._legend.boundingRect().contains(local)
        if not inside:
            super().contextMenuEvent(event)
            return
        hit = self._legend.hit(local)
        menu = QMenu(self)
        menu.addAction("添加图例项…", self._add_legend_cell_dialog)
        if hit is not None:
            cell = hit[0]
            if cell.role == "line" and cell.style_key:
                menu.addAction("编辑线条样式…", lambda c=cell: self._edit_line_style(c))
            else:
                menu.addAction("编辑名称和图标…", lambda c=cell: self._edit_legend_symbol(c))
                reset = menu.addAction("恢复默认名称和图标")
                reset.setEnabled(cell.kind in self._icons or cell.kind in self._labels)
                reset.triggered.connect(
                    lambda _checked=False, c=cell: self.set_legend_symbol(
                        c.kind,
                        default_legend_label(c.kind, self._legend_cells),
                        "",
                    )
                )
            menu.addAction("删除此项", lambda c=cell: self.remove_legend_cell(c))
        menu.addSeparator()
        menu.addAction("恢复内置图例表", self.reset_legend_cells)
        self._popup_menu(menu, _context_menu_global_pos(event))

    def _popup_menu(self, menu: QMenu, global_pos: QPoint) -> None:
        """弹出右键菜单。测试可替换这一处，避免卡住事件循环。"""
        menu.exec(global_pos)

    def resizeEvent(self, event) -> None:  # noqa: N802
        super().resizeEvent(event)
        if self.has_image() and not self._user_adjusted:
            self._fit()
        else:
            self._refresh_live_tiles()

    def _moved_anchors(self) -> dict[str, tuple[float, float] | None]:
        if self._image.isNull():
            return {"title": None, "note": None, "legend": None, "north": None}
        return {
            "title": self._title.fraction(self._image.width(), self._image.height()),
            "note": self._note_item.fraction(self._image.width(), self._image.height()),
            "legend": self._legend.fraction(self._image.width(), self._image.height()),
            "north": self._north.fraction(self._image.width(), self._image.height()),
        }

    def _sync_layers(self, anchors: dict[str, tuple[float, float] | None]) -> None:
        """按当前文字刷新图层。拖过的层用比例位置，其余回到默认位置。"""
        if self._image.isNull():
            return
        width = self._image.width()
        height = self._image.height()
        self._title.set_content(self._title_text, self._font, width)
        self._place(self._title, anchors.get("title"), default_title_origin(width, height, self._title_text or "图", self._font))
        self._title.setVisible(bool(self._title_text))

        self._note_item.set_content(
            self._note_heading,
            self._note_body,
            self._font,
            width,
            heading_px=self._note_heading_px,
            body_px=self._note_body_px,
            sheet_height=height,
            inset=self._sheet_inset,
        )
        self._place(
            self._note_item,
            anchors.get("note"),
            default_note_origin(
                width,
                height,
                self._note_heading,
                self._note_body,
                self._font,
                heading_px=self._note_heading_px,
                body_px=self._note_body_px,
                inset=self._sheet_inset,
            ),
        )
        self._note_item.setVisible(bool(self._note_heading or self._note_body))

        shown = self._shown_legend_cells()
        self._legend.set_inset(self._sheet_inset)
        self._legend.set_cells(shown)
        self._legend.set_content(self._font, width)
        geom = _legend_geom(width, shown, inset=self._sheet_inset)
        self._place(
            self._legend,
            anchors.get("legend"),
            QPointF(
                max(self._sheet_inset, width - geom.box_width - geom.margin),
                max(self._sheet_inset, height - geom.box_height - geom.margin),
            ),
        )
        self._legend.set_styles(self._style_pairs())
        self._legend.set_icons(self._icons)
        self._legend.set_labels(self._labels)
        self._legend.setVisible(self._show_legend)
        self._fit_legend_inside_sheet(snap=self._legend.user_moved)

        # 指北针：图例含该项才显示；默认右上角（中心约 0.92, 0.08）。
        size = max(40.0, min(width, height) * 0.045)
        self._north.set_size(size)
        default_north = QPointF(width * 0.92 - size / 2, height * 0.08 - size / 2)
        self._place(self._north, anchors.get("north"), default_north)
        self._north.setVisible(legend_includes_north(self._legend_cells))
        self._fit_note_beside_legend()

    def set_sheet(self, image: QImage, note: str, facts: SheetFacts | None) -> None:
        """
        换上新的底图，并按事实几何重建线路和地名。

        用户已经摆上的设施和文字会留下来：设施按经纬度重投，文字按比例重摆。
        换图后撤销栈清空，因为旧对象已经不在了。
        """
        self._remember_line_label_overrides()
        markers = self._marker_records()
        texts = self._text_records()
        old_width = self._image.width()
        self._undo.clear()
        self._remove_user_items()
        self.set_image(image, note)
        new_width = self._image.width()
        reference = old_width if old_width > 0 else self._style_reference_width
        if reference > 0 and new_width > 0 and reference != new_width:
            factor = new_width / reference
            self._styles = {
                key: replace(style, width=style.width * factor) for key, style in self._styles.items()
            }
            texts = tuple(
                PlacedText(
                    item.text,
                    item.x,
                    item.y,
                    replace(item.style, pixel_size=max(10, round(item.style.pixel_size * factor))),
                )
                for item in texts
            )
        self._style_reference_width = new_width
        self._facts = facts
        self._live_tiles.set_sheet(self._image.width(), self._image.height())
        self._rebuild_facts()
        self._refresh_live_tiles()
        if not self._annotation_bound:
            self._restore_markers(markers)
        self._restore_texts(texts)
        self._legend.set_styles(self._style_pairs())
        self._legend.set_icons(self._icons)
        self._legend.set_labels(self._labels)

    @property
    def text_style(self) -> TextStyle:
        """下一次添加文字时用的样式。"""
        return self._text_style

    @property
    def undo(self) -> SheetPreviewUndo:
        """撤销栈。对话框用它挂按钮和快捷键。"""
        return self._undo

    def edits(self) -> SheetEdits:
        """当前用户编辑。线宽和字号按这张预览图的像素记。"""
        width = self._image.width()
        styles = tuple((style.key, style.color, style.width) for style in self._styles.values())
        customized = self._legend_cells != list(LEGEND_CELLS)
        return SheetEdits(
            line_styles=styles,
            markers=tuple((kind, lon, lat) for kind, lon, lat, _pin_id in self._marker_records()),
            texts=tuple(self._text_records()),
            icons=tuple(self._icons.items()),
            labels=tuple(self._labels.items()),
            line_label_pos=tuple(self._line_label_records()),
            legend_cells=encode_legend_cells(self._legend_cells) if customized else (),
            hidden_feature_ids=tuple(
                sorted(
                    self._hidden_feature_ids
                    | {f"label|{feature_id}" for feature_id in self._hidden_label_ids}
                )
            ),
            reference_width=width,
        )

    def legend_cells(self) -> list[LegendCell]:
        """当前图例表的副本。"""
        return list(self._legend_cells)

    def sheet_facts(self) -> SheetFacts | None:
        """当前预览用的事实几何。还没出图时返回 ``None``。"""
        return self._facts

    def _shown_legend_cells(self) -> list[LegendCell]:
        """图面上的图例只列当前画出的层。完整图例表仍留给编辑。"""
        return list(
            legend_cells_for_sheet(
                self._legend_cells,
                visible_line_keys=tuple(self._visible_line_keys),
                visible_place_keys=tuple(self._visible_place_keys),
                north_visible=legend_includes_north(self._legend_cells),
            )
        )

    def _refresh_legend_display(self) -> None:
        """画出勾选变了，图例格子跟着增减。"""
        if self.has_image():
            self._sync_layers(self._moved_anchors())
            return
        self._legend.set_cells(self._shown_legend_cells())

    def add_text(self, text: str | None = None) -> None:
        """
        在图上加一段可拖动的文字。

        不传文字时先打开样式对话框。没有底图时不做任何事。
        """
        if not self.has_image():
            return
        style = self._text_style
        if text is None:
            dialog = _TextStyleDialog(self, "文字", style)
            if dialog.exec() != QDialog.DialogCode.Accepted:
                return
            text, style = dialog.values()
            self._text_style = style
            self.edits_changed.emit()
        if self._facts is not None:
            left, top, content_width, content_height = self._facts.content
            pos = QPointF(left + content_width * 0.35, top + content_height * 0.4)
        else:
            pos = QPointF(self._image.width() * 0.35, self._image.height() * 0.45)
        self._undo.push(AddTextCommand(self, text, pos, style))

    def add_text_at(
        self,
        text: str,
        pos: QPointF,
        style: TextStyle,
        *,
        record_undo: bool = True,
    ) -> FreeTextItem | None:
        """在指定位置放下文字。撤销命令内部会关掉 ``record_undo``。"""
        if not self.has_image():
            return None
        if record_undo:
            self._undo.push(AddTextCommand(self, text, pos, style))
            return self._free_texts[-1] if self._free_texts else None
        item = self._add_text_item(text, pos, style)
        self._scene.clearSelection()
        item.setSelected(True)
        return item

    def bind_annotation_pins(self) -> None:
        """设施改由标注图钉承担。换底图时不再按旧的像素记录还原。"""
        self._annotation_bound = True

    def overlay_annotation_lines(self, lines: list[object]) -> None:
        """
        按标注文档在图幅上叠可点的手绘折线。

        预览底图不烘这些线，关闭长度、改颜色之后不必重画整张图。
        """
        self._annotation_line_source = list(lines)
        self._place_annotation_lines()

    def annotation_line(self, line_id: str) -> LineAnnotation | None:
        """预览里当前这条手绘线。出图页据此写回标注。"""
        for item in self._annotation_lines:
            if item.annotation_id == line_id:
                return item.line
        return None

    def _on_scene_selection_changed(self) -> None:
        """图面选中项变了，通知工具条刷新「线条样式」。"""
        self.annotation_line_selection_changed.emit()

    def selected_annotation_line(self) -> AnnotationLineItem | None:
        """当前选中的手绘折线。没选中时返回 ``None``。"""
        for item in self._scene.selectedItems():
            if isinstance(item, AnnotationLineItem) and item.isVisible():
                return item
        return None

    def edit_selected_annotation_line(self) -> None:
        """工具条入口：改当前选中手绘线的颜色、线宽和长度标注。"""
        item = self.selected_annotation_line()
        if item is not None:
            self._edit_annotation_line(item)

    def overlay_annotation_pins(self, pins: list[object]) -> None:
        """
        按标注文档在图幅上叠可拖动的图钉。

        参数:
            pins: ``PinAnnotation`` 列表。不在当前图幅内的跳过。
        """
        if self._facts is None:
            return
        self._annotation_pin_source = list(pins)
        self._suppress_marker_signal = True
        try:
            for item in list(self._user_markers):
                self._scene.removeItem(item)
            self._user_markers.clear()
            width = self._image.width()
            height = self._image.height()
            self._overlay_pins(pins, width, height)
        finally:
            self._suppress_marker_signal = False

    def _overlay_pins(self, pins: list[object], width: int, height: int) -> None:
        if self._facts is None:
            return
        for pin in pins:
            kind = getattr(pin, "symbol_key", "")
            lon = getattr(pin, "lon", None)
            lat = getattr(pin, "lat", None)
            pin_id = getattr(pin, "id", "")
            if not kind or lon is None or lat is None:
                continue
            x, y = self._facts.view.lonlat_to_pixel(float(lon), float(lat))
            if not (0 <= x <= width and 0 <= y <= height):
                continue
            item = self.place_marker(
                str(kind),
                QPointF(x, y),
                record_undo=False,
                annotation_id=str(pin_id),
            )
            if item is not None:
                item.set_label(
                    str(getattr(pin, "label", "") or ""),
                    self._pin_label_visible(pin),
                    pin_show_label=bool(getattr(pin, "show_label", True)),
                )

    def _pin_label_visible(self, pin: object) -> bool:
        """图钉名称是否画出。图钉自己关掉，或名称树关掉这一枚，都不写。"""
        pin_id = str(getattr(pin, "id", "") or "")
        show_label = bool(getattr(pin, "show_label", True))
        return self._name_visibility.pin_name_visible(pin_id, show_label=show_label)

    def _apply_pin_labels(self) -> None:
        """名称勾选变了之后，按同一份状态重写设施名称。"""
        by_id = {
            str(getattr(pin, "id", "") or ""): pin
            for pin in self._annotation_pin_source
            if getattr(pin, "id", "")
        }
        for item in self._user_markers:
            pin = by_id.get(item.annotation_id)
            if pin is None:
                continue
            item.set_label(
                str(getattr(pin, "label", "") or ""),
                self._pin_label_visible(pin),
                pin_show_label=bool(getattr(pin, "show_label", True)),
            )

    def place_marker(
        self,
        kind: str,
        scene_pos: QPointF,
        *,
        record_undo: bool = True,
        annotation_id: str = "",
    ) -> UserMarkerItem | None:
        """
        在图面上放一个设施图标。

        参数:
            kind: ``office`` / ``forklift`` / ``house``。
            scene_pos: 图标中心，图像素。

        返回:
            新建的图标。落在图外或还没有底图时返回 ``None``。
        """
        if not self._inside_sheet(scene_pos):
            return None
        if record_undo:
            self._undo.push(AddMarkerCommand(self, kind, scene_pos))
            return self._user_markers[-1] if self._user_markers else None
        item = UserMarkerItem(
            kind,
            marker_color(kind, self._legend_cells),
            self._icons.get(kind, ""),
            annotation_id=annotation_id,
        )
        item.set_symbol_size(self._marker_size_for(kind))
        item.setPos(scene_pos)
        self._scene.addItem(item)
        self._user_markers.append(item)
        self._scene.clearSelection()
        item.setSelected(True)
        if not record_undo and not self._suppress_marker_signal:
            self.markers_changed.emit()
        return item

    def set_line_style(
        self,
        key: str,
        color: str,
        width: float,
        *,
        record_undo: bool = True,
    ) -> None:
        """改一种线条的颜色和线宽。几何不动。"""
        style = self._styles.get(key)
        if style is None or width <= 0:
            return
        new_style = replace(style, color=color, width=width)
        if record_undo and (style.color != color or style.width != width):
            self._undo.push(LineStyleCommand(self, key, style, new_style))
            return
        self._styles[key] = new_style
        self._apply_line_styles()
        self._commit_session_legend()
        self.edits_changed.emit()

    def _fit_legend_inside_sheet(self, *, snap: bool = False) -> None:
        """图例留在图框内侧。靠近边框时吸回和说明框相同的内边距。"""
        if self._image.isNull() or not self._legend.isVisible():
            return
        fitted_x, fitted_y = fit_legend_inside_sheet(
            legend_x=self._legend.pos().x(),
            legend_y=self._legend.pos().y(),
            legend_width=self._legend.content_width(),
            legend_height=self._legend.content_height(),
            sheet_width=self._image.width(),
            sheet_height=self._image.height(),
            gap=self._sheet_inset,
            snap=snap,
        )
        if (
            abs(fitted_x - self._legend.pos().x()) > 0.5
            or abs(fitted_y - self._legend.pos().y()) > 0.5
        ):
            self._legend.place(QPointF(fitted_x, fitted_y))

    def _fit_note_beside_legend(self, *, snap_bottom: bool = False) -> None:
        """说明留在图框内侧。内容变高时底边跟着上收，靠近下边框时再吸住。"""
        if self._image.isNull() or not self._note_item.isVisible():
            return
        width = self._image.width()
        height = self._image.height()
        legend_left = float(width)
        if self._legend.isVisible():
            legend_left = self._legend.pos().x()
        fitted_x, fitted_y, fitted_width = fit_note_inside_sheet(
            note_x=self._note_item.pos().x(),
            note_y=self._note_item.pos().y(),
            note_width=self._note_item.content_width(),
            note_height=self._note_item.boundingRect().height(),
            legend_left=legend_left,
            sheet_width=width,
            sheet_height=height,
            gap=self._sheet_inset,
            snap_bottom=snap_bottom or not self._note_item.user_moved,
        )
        current_width = self._note_item.content_width()
        if abs(fitted_width - current_width) > 0.5:
            self._note_item.set_wrap_width(fitted_width)
            self._note_item.reflow()
            fitted_x, fitted_y, fitted_width = fit_note_inside_sheet(
                note_x=fitted_x,
                note_y=fitted_y,
                note_width=self._note_item.content_width(),
                note_height=self._note_item.boundingRect().height(),
                legend_left=legend_left,
                sheet_width=width,
                sheet_height=height,
                gap=self._sheet_inset,
                snap_bottom=True,
            )
        if (
            abs(fitted_x - self._note_item.pos().x()) > 0.5
            or abs(fitted_y - self._note_item.pos().y()) > 0.5
        ):
            self._note_item.place(QPointF(fitted_x, fitted_y))

    def _place(self, item: _SheetLayer, anchor: tuple[float, float] | None, default: QPointF) -> None:
        if anchor is None or self._image.isNull():
            item.place(default)
            return
        item.place(QPointF(anchor[0] * self._image.width(), anchor[1] * self._image.height()))
        item.mark_moved()

    def _pan_modifier_down(self, _event: QMouseEvent) -> bool:
        """按住空格时左键当作平移，方便放大后看局部。"""
        return self._space_down

    def _line_label_drag_allowed(self, event: QMouseEvent) -> bool:
        """线路名称默认不抢画布平移；按住 Alt 才拖名称。"""
        return bool(event.modifiers() & Qt.KeyboardModifier.AltModifier)

    def _start_pan(self, pos: QPointF) -> None:
        """开始拖动画布。抓鼠标，移出窗口仍能跟手。"""
        self._dragging = True
        self._last = pos
        self.setCursor(Qt.CursorShape.ClosedHandCursor)
        self.viewport().grabMouse()
        self.setFocus(Qt.FocusReason.MouseFocusReason)

    def _stop_pan(self) -> None:
        """结束平移，松开鼠标抓取。"""
        if not self._dragging:
            return
        self._dragging = False
        self.setCursor(Qt.CursorShape.OpenHandCursor)
        if self.viewport().mouseGrabber() is self.viewport():
            self.viewport().releaseMouse()

    def _items_at(self, view_pos: QPointF) -> list[QGraphicsItem]:
        """
        光标下真正命中外形的对象。

        ``QGraphicsView.items`` 会把线路外接矩形里的空白也算进去。
        这里再按 ``shape()`` 收一次，空白处才能继续拖动画布。
        """
        point = QPoint(int(view_pos.x()), int(view_pos.y()))
        scene = self.mapToScene(point)
        hits: list[QGraphicsItem] = []
        for item in self.items(point):
            if not item.isVisible():
                continue
            if item.shape().contains(item.mapFromScene(scene)):
                hits.append(item)
        return hits

    def _movable_at(self, pos: QPointF, *, allow_line_label: bool = False) -> QGraphicsItem | None:
        """光标下可拖的对象。线路名称默认不算，避免挡住平移。"""
        for item in self._items_at(pos):
            if not (item.flags() & QGraphicsItem.GraphicsItemFlag.ItemIsMovable):
                continue
            if isinstance(item, FactLabelItem) and not allow_line_label:
                continue
            return item
        return None

    def _fit(self) -> None:
        """把整张预览放进当前窗口。"""
        scale = self._fit_scale()
        self._scale = scale
        width = self._image.width() * scale
        height = self._image.height() * scale
        self._origin = QPointF((self.width() - width) / 2, (self.height() - height) / 2)
        self._sync_view()

    def _fit_scale(self) -> float:
        if not self.has_image() or self.width() < 2 or self.height() < 2:
            return 1.0
        fit = min(self.width() / self._image.width(), self.height() / self._image.height())
        # 整图不要贴住窗口上下边，留一点空隙方便看图框。
        return fit * 0.94

    def _sync_view(self) -> None:
        """视口坐标 = 原点 + 比例 × 图面坐标。"""
        self.resetTransform()
        self.translate(self._origin.x(), self._origin.y())
        self.scale(self._scale, self._scale)
        # 场景比图幅大，滚动条会自己偏一截。位置只认上面的变换，滚动条固定在 0。
        self.horizontalScrollBar().setValue(0)
        self.verticalScrollBar().setValue(0)
        self._apply_mark_scale()
        self._refresh_live_tiles()

    def set_basemap(
        self,
        basemap: TileSource | None,
        overlay: TileSource | None,
        *,
        baked_zoom: int = 0,
        allow_network: bool = True,
    ) -> None:
        """记下当前底图。放大后按屏幕比例另取更高一级的瓦片。"""
        self._baked_zoom = max(0, int(baked_zoom))
        self._basemap_network = bool(allow_network)
        same_source = (
            basemap == self._basemap_source
            and overlay == self._overlay_source
            and self._tile_layer is not None
            and self._tile_layer.allow_network == self._basemap_network
        )
        if same_source or (basemap is None and self._tile_layer is None and overlay is None):
            self._basemap_source = basemap
            self._overlay_source = overlay
            self._refresh_live_tiles()
            return
        self._shutdown_tile_layers()
        self._basemap_source = basemap
        self._overlay_source = overlay
        if basemap is not None:
            self._tile_layer = XyzTileLayer(self, source=basemap, allow_network=self._basemap_network)
            self._tile_layer.tiles_ready.connect(self._on_live_tiles_ready)
        if overlay is not None:
            self._overlay_layer = XyzTileLayer(self, source=overlay, allow_network=self._basemap_network)
            self._overlay_layer.tiles_ready.connect(self._on_live_tiles_ready)
        self._live_tiles.set_sheet(self._image.width(), self._image.height())
        self._refresh_live_tiles()

    def live_basemap_zoom(self) -> int:
        """当前屏幕比例需要的瓦片级别。没有底图或事实时返回 0。"""
        if self._basemap_source is None or self._facts is None or self._facts.view.scale <= 0:
            return 0
        screen_scale = self._facts.view.scale * max(self._scale, 1e-9)
        return self._basemap_source.clamp_zoom(zoom_for_scale(screen_scale))

    def live_basemap_active(self) -> bool:
        """屏幕上的图已经比出图时的瓦片更细，这时才盖上高清层。"""
        return self._needs_live_tiles()

    def tile_layer(self) -> XyzTileLayer | None:
        """当前高清底图层。没有底图时为空。"""
        return self._tile_layer

    def overlay_layer(self) -> XyzTileLayer | None:
        """当前高清注记层。"""
        return self._overlay_layer

    def visible_live_tiles(self) -> list[tuple[int, int, int]]:
        """视口里线路区当前需要的瓦片。"""
        return self._visible_live_tiles()

    def _needs_live_tiles(self) -> bool:
        """屏幕上的图已经比出图时的瓦片更细，继续用旧图会发糊。"""
        if self._tile_layer is None or self._facts is None:
            return False
        needed = self.live_basemap_zoom()
        if self._baked_zoom <= 0:
            return needed > 0
        return needed > self._baked_zoom

    def _refresh_live_tiles(self) -> None:
        """按当前视口预取瓦片，并让高清层决定要不要盖住旧底图。"""
        self._live_tiles.prepareGeometryChange()
        self._live_tiles.update()
        if not self._needs_live_tiles():
            return
        keys = self._visible_live_tiles()
        if self._tile_layer is not None:
            self._tile_layer.prefetch(keys)
        if self._overlay_layer is not None:
            self._overlay_layer.prefetch(keys)

    def _on_live_tiles_ready(self) -> None:
        self._live_tiles.update()
        self.viewport().update()

    def _visible_live_tiles(self) -> list[tuple[int, int, int]]:
        """视口里线路区覆盖到的瓦片。"""
        bounds = self._visible_content_mercator()
        if bounds is None or self._basemap_source is None:
            return []
        return covering_tiles(
            bounds,
            self.live_basemap_zoom(),
            limit=160,
            gcj_grid=self._basemap_source.grid.needs_correction,
        )

    def _visible_content_mercator(self) -> tuple[float, float, float, float] | None:
        """当前看得见的线路区，换成墨卡托外包。"""
        if self._facts is None or self._scale <= 0:
            return None
        left, top, width, height = self._facts.content
        view_left = (0.0 - self._origin.x()) / self._scale
        view_top = (0.0 - self._origin.y()) / self._scale
        view_right = (self.width() - self._origin.x()) / self._scale
        view_bottom = (self.height() - self._origin.y()) / self._scale
        x0 = max(left, min(view_left, view_right))
        y0 = max(top, min(view_top, view_bottom))
        x1 = min(left + width, max(view_left, view_right))
        y1 = min(top + height, max(view_top, view_bottom))
        if x1 <= x0 or y1 <= y0:
            return None
        # 边缘多留一点，避免视口边上缺一块瓦片。
        pad = 8.0
        corners = (
            (x0 - pad, y0 - pad),
            (x1 + pad, y0 - pad),
            (x0 - pad, y1 + pad),
            (x1 + pad, y1 + pad),
        )
        xs: list[float] = []
        ys: list[float] = []
        for image_x, image_y in corners:
            merc_x, merc_y = self._facts.view.pixel_to_mercator(image_x, image_y)
            xs.append(merc_x)
            ys.append(merc_y)
        if not xs:
            return None
        return min(xs), min(ys), max(xs), max(ys)

    def mercator_to_scene(self) -> QTransform:
        """墨卡托米 → 预览图像素。高清瓦片先落到图面上，再由视图放大。"""
        view = self._facts.view if self._facts is not None else None
        if view is None or view.scale == 0:
            return QTransform()
        # 与 SheetView.lonlat_to_pixel 同一套：先减中心、再按出图旋转，最后落到图像素。
        # x' = origin_x + scale * (cos*(x-cx) - sin*(y-cy))
        # y' = origin_y - scale * (sin*(x-cx) + cos*(y-cy))
        cos_r = math.cos(view.rotation)
        sin_r = math.sin(view.rotation)
        a = view.scale * cos_r
        b = -view.scale * sin_r
        c = view.origin_x - view.scale * (cos_r * view.center_x - sin_r * view.center_y)
        d = -view.scale * sin_r
        e = -view.scale * cos_r
        f = view.origin_y + view.scale * (sin_r * view.center_x + cos_r * view.center_y)
        return QTransform(a, d, b, e, c, f)

    def mercator_to_viewport(self) -> QTransform:
        """墨卡托米 → 视口像素。用来核对高清瓦片有没有跟线路落在同一处。"""
        canvas = QTransform(self._scale, 0.0, 0.0, self._scale, self._origin.x(), self._origin.y())
        return self.mercator_to_scene() * canvas

    def shutdown_basemap(self) -> None:
        """页签关闭前停掉高清瓦片请求，避免回调打到已经释放的画布。"""
        self._shutdown_tile_layers()

    def _shutdown_tile_layers(self) -> None:
        for layer in (self._tile_layer, self._overlay_layer):
            if layer is not None:
                layer.shutdown()
                layer.deleteLater()
        self._tile_layer = None
        self._overlay_layer = None

    def _style_pairs(self) -> dict[str, tuple[str, float]]:
        return {key: (style.color, style.width) for key, style in self._styles.items()}

    def _legend_hit(self, view_pos: QPointF) -> tuple[LegendCell, bool] | None:
        """视口坐标落到图例的哪一格。图例没显示时返回 ``None``。"""
        if not self._legend.isVisible():
            return None
        scene = self.mapToScene(QPoint(int(view_pos.x()), int(view_pos.y())))
        return self._legend.hit(self._legend.mapFromScene(scene))

    def _inside_sheet(self, scene_pos: QPointF) -> bool:
        if self._image.isNull():
            return False
        return QRectF(0, 0, self._image.width(), self._image.height()).contains(scene_pos)

    def _rebuild_facts(self) -> None:
        """按当前事实重建线路和地名。用户摆的东西不在这里。"""
        # 手绘线挂在裁剪根下。先丢掉 Python 引用，再拆根，避免对已销毁对象再 removeItem。
        self._annotation_lines.clear()
        if self._fact_root is not None:
            self._scene.removeItem(self._fact_root)
            self._fact_root = None
        self._line_labels.clear()
        facts = self._facts
        if facts is None:
            self._clear_annotation_line_items()
            return
        left, top, content_width, content_height = facts.content
        root = FactClipItem(QRectF(left, top, content_width, content_height))
        root.setZValue(1.1)
        self._scene.addItem(root)
        self._fact_root = root
        fallback = resolved_line_styles((), self._legend_cells)
        for line in facts.lines:
            if len(line.points) < 2:
                continue
            if line.feature_id and line.feature_id in self._hidden_feature_ids:
                continue
            path = QPainterPath()
            path.moveTo(*line.points[0])
            for point in line.points[1:]:
                path.lineTo(*point)
            style = self._styles.get(line.key)
            if style is not None:
                color, width = style.color, style.width
            else:
                color, width = fallback.get(line.key, ("#333333", 1.5))
            item = FactLineItem(
                line.key,
                path,
                color,
                width,
                dashed=line.dashed,
                feature_id=line.feature_id,
                railway=line.key == "railway",
            )
            item.setParentItem(root)
            item.setVisible(line.key in self._visible_line_keys)
            label_hidden = bool(line.feature_id) and line.feature_id in self._hidden_label_ids
            if line.label and line.label_at is not None and not label_hidden and not line.hide_label:
                label = FactLabelItem(
                    line.key,
                    line.label,
                    self._font,
                    feature_id=line.feature_id,
                    source_id=line.source_id,
                )
                override = self._line_label_overrides.get((line.key, line.label))
                if override is not None:
                    x, y = facts.view.lonlat_to_pixel(*override)
                    label.set_user_pos(QPointF(x, y))
                else:
                    label.place_left_of(QPointF(*line.label_at), content_left=facts.content[0])
                label.setParentItem(root)
                label.setVisible(line.key in self._visible_line_keys)
                self._line_labels.append(label)
        for place in facts.places:
            if place.feature_id and place.feature_id in self._hidden_feature_ids:
                continue
            mark = PlaceMarkItem(
                place.kind,
                place.name,
                self._font,
                self._icons.get(place.kind, ""),
                feature_id=place.feature_id,
                level=place.level,
            )
            mark.set_layout_hidden(place.hide_name)
            mark.set_name_visible(self._name_visibility.place_name_visible(place.level))
            if place.name_at is not None:
                mark.set_name_at(QPointF(place.name_at[0] - place.x, place.name_at[1] - place.y))
            mark.setPos(place.x, place.y)
            mark.setParentItem(root)
            mark.setVisible(not place.level or place.level in self._visible_place_keys)
        self._apply_line_visibility()
        self._place_annotation_lines()
        self._apply_mark_scale()

    def _clear_annotation_line_items(self) -> None:
        """从图面上拿掉手绘折线图层，源数据留着，换图后再叠。"""
        for item in list(self._annotation_lines):
            if item.scene() is self._scene:
                self._scene.removeItem(item)
        self._annotation_lines.clear()

    def _place_annotation_lines(self) -> None:
        """按当前视图把手绘折线投到图幅上，并裁到线路区内。"""
        self._clear_annotation_line_items()
        if self._facts is None or self._image.isNull():
            return
        left, top, content_width, content_height = self._facts.content
        clip = (left, top, left + content_width, top + content_height)
        for raw in self._annotation_line_source:
            if not isinstance(raw, LineAnnotation) or not raw.is_valid or not raw.visible:
                continue
            pixels = [
                self._facts.view.lonlat_to_pixel(float(lon), float(lat))
                for lon, lat in raw.vertices
            ]
            pieces = clip_polyline_to_bounds(pixels, clip)
            if not pieces:
                continue
            longest = max(pieces, key=len)
            for piece in pieces:
                points = tuple(QPointF(x, y) for x, y in piece)
                item = AnnotationLineItem(raw, points, show_length=piece is longest)
                item.set_master_show_length(self._show_annotation_lengths)
                if self._fact_root is not None:
                    item.setParentItem(self._fact_root)
                else:
                    self._scene.addItem(item)
                self._annotation_lines.append(item)

    def _annotation_line_at(self, view_pos: QPointF) -> AnnotationLineItem | None:
        """光标下的手绘折线。点在长度文字上也算。"""
        for item in self._items_at(view_pos):
            if isinstance(item, AnnotationLineItem):
                return item
        return None

    def _popup_annotation_line_menu(self, item: AnnotationLineItem, global_pos: QPoint) -> None:
        """手绘线右键：改样式、关长度、删除。"""
        item.setSelected(True)
        menu = QMenu(self)
        menu.addAction("编辑线条样式…", lambda current=item: self._edit_annotation_line(current))
        if item.line.show_length:
            menu.addAction("关闭长度标注", lambda current=item: self._set_annotation_line_length(current, False))
        else:
            menu.addAction("显示长度标注", lambda current=item: self._set_annotation_line_length(current, True))
        menu.addAction("删除折线", lambda current=item: self._remove_annotation_line(current.annotation_id))
        self._popup_menu(menu, global_pos)

    def _edit_annotation_line(self, item: AnnotationLineItem) -> None:
        """改一条手绘线的颜色、线宽和长度开关。"""
        style = LineStyle(item.annotation_id, "手绘线", item.line.color, item.line.width_px)
        dialog = LineStyleDialog(self, style, show_length=item.line.show_length)
        if dialog.exec() != QDialog.DialogCode.Accepted:
            return
        color, width = dialog.values()
        show_length = dialog.show_length()
        updated = replace(
            item.line,
            color=color,
            width_px=width,
            show_length=item.line.show_length if show_length is None else show_length,
        )
        self._apply_annotation_line_style(updated)
        self._remember_annotation_line(updated)
        if not self._suppress_line_signal:
            self.annotation_line_restyled.emit(updated.id)

    def _set_annotation_line_length(self, item: AnnotationLineItem, visible: bool) -> None:
        """打开或关掉一条手绘线的长度文字。"""
        item.set_show_length(visible)
        self._apply_annotation_line_style(item.line)
        self._remember_annotation_line(item.line)
        if not self._suppress_line_signal:
            self.annotation_line_restyled.emit(item.annotation_id)

    def _remove_annotation_line(self, line_id: str) -> None:
        """从预览拿掉一条手绘线，并通知出图页写回标注。"""
        self._annotation_line_source = [
            line
            for line in self._annotation_line_source
            if not (isinstance(line, LineAnnotation) and line.id == line_id)
        ]
        self._place_annotation_lines()
        if not self._suppress_line_signal:
            self.annotation_line_removed.emit(line_id)

    def _apply_annotation_line_style(self, line: LineAnnotation) -> None:
        """同一条手绘线被裁成几截时，样式要一起改。"""
        for item in self._annotation_lines:
            if item.annotation_id == line.id:
                item.apply_line(line)

    def _remember_annotation_line(self, line: LineAnnotation) -> None:
        """样式改完后同步源列表，避免重建图幅时回到旧外观。"""
        updated: list[object] = []
        for raw in self._annotation_line_source:
            if isinstance(raw, LineAnnotation) and raw.id == line.id:
                updated.append(line)
            else:
                updated.append(raw)
        self._annotation_line_source = updated

    def _apply_line_styles(self) -> None:
        """把当前线条样式套到已经建好的线路和图例上。"""
        if self._fact_root is not None:
            for item in self._fact_root.childItems():
                if not isinstance(item, FactLineItem):
                    continue
                style = self._styles.get(item.style_key)
                if style is None:
                    continue
                pen = item.pen()
                pen.setColor(QColor(style.color))
                pen.setWidthF(max(style.width, 0.6))
                item.prepareGeometryChange()
                item.setPen(pen)
        self._legend.set_styles(self._style_pairs())
        self._refresh_custom_icons()
        self._apply_line_visibility()

    def _apply_mark_scale(self) -> None:
        """路名、地名和地名符号按屏幕大小画，不随预览放大一起变大。"""
        view_scale = self._scale if self._scale > 1e-6 else 1.0
        for label in self._line_labels:
            label.set_view_scale(view_scale)
        if self._fact_root is None:
            return
        for child in self._fact_root.childItems():
            if isinstance(child, PlaceMarkItem):
                child.set_view_scale(view_scale)

    def _apply_line_visibility(self) -> None:
        """按图例勾选隐藏线路；名称是否写出另看名称树。"""
        if self._fact_root is None:
            return
        for item in self._fact_root.childItems():
            if isinstance(item, FactLineItem):
                item.setVisible(item.style_key in self._visible_line_keys)
            elif isinstance(item, FactLabelItem):
                line_on = item.style_key in self._visible_line_keys
                name_on = self._name_visibility.line_name_visible(
                    item.style_key,
                    feature_id=item.source_id,
                )
                label_hidden = bool(item.feature_id) and item.feature_id in self._hidden_label_ids
                item.setVisible(line_on and name_on and not label_hidden)
            elif isinstance(item, PlaceMarkItem):
                item.setVisible(not item.level or item.level in self._visible_place_keys)
                item.set_name_visible(self._name_visibility.place_name_visible(item.level))

    def _edit_line_style(self, cell: LegendCell) -> None:
        style = self._styles.get(cell.style_key)
        if style is None:
            return
        dialog = LineStyleDialog(self, style)
        if dialog.exec() != QDialog.DialogCode.Accepted:
            return
        color, width = dialog.values()
        self.set_line_style(style.key, color, width)

    def _move_ghost(self, view_pos: QPointF) -> None:
        scene_pos = self.mapToScene(QPoint(int(view_pos.x()), int(view_pos.y())))
        if self._ghost is None:
            self._ghost = UserMarkerItem(
                self._extract_kind,
                marker_color(self._extract_kind, self._legend_cells),
                self._icons.get(self._extract_kind, ""),
            )
            self._ghost.setOpacity(0.85)
            self._ghost.setFlag(QGraphicsItem.GraphicsItemFlag.ItemIsMovable, False)
            self._scene.addItem(self._ghost)
        self._ghost.setPos(scene_pos)

    def _clear_ghost(self) -> None:
        if self._ghost is not None:
            self._scene.removeItem(self._ghost)
            self._ghost = None

    def _begin_move_tracking(self, view_pos: QPointF, *, allow_line_label: bool = False) -> None:
        """拖动开始：只记下按下时的位置，拖动过程中不再入栈。"""
        self._move_starts.clear()
        watched = {item for item in self._scene.selectedItems() if item.isVisible()}
        hit = self._movable_at(view_pos, allow_line_label=allow_line_label)
        if hit is not None:
            watched.add(hit)
        for item in watched:
            if not (item.flags() & QGraphicsItem.GraphicsItemFlag.ItemIsMovable):
                continue
            self._move_starts[id(item)] = (
                item,
                QPointF(item.pos()),
                bool(getattr(item, "user_moved", False)),
            )

    def _finish_move_tracking(self) -> None:
        """拖动结束：有位移才记一笔撤销。"""
        if not self._move_starts:
            return
        moves: list[tuple[object, QPointF, bool, QPointF]] = []
        for item, old, was_user in self._move_starts.values():
            try:
                new = QPointF(item.pos())  # type: ignore[attr-defined]
            except RuntimeError:
                continue
            if (new - old).manhattanLength() < 1.0:
                continue
            if isinstance(item, FactLabelItem):
                item.mark_user_moved()
            moves.append((item, old, was_user, new))
        self._move_starts.clear()
        if not moves:
            return
        self._undo.push(MoveItemsCommand(moves, on_changed=self._on_move_committed))

    def _on_move_committed(self) -> None:
        """拖动入栈或撤销后，刷新线路名称覆盖并通知配置保存。"""
        self._remember_line_label_overrides()
        self.edits_changed.emit()
        if not self._suppress_marker_signal:
            self.markers_changed.emit()

    def _remember_line_label_overrides(self) -> None:
        """把用户拖过的线路名称记成经纬度，换底图后还能还原。"""
        if self._facts is None:
            return
        for item in self._line_labels:
            if not item.user_moved:
                continue
            lon, lat = self._facts.view.pixel_to_lonlat(item.pos().x(), item.pos().y())
            self._line_label_overrides[(item.style_key, item.text)] = (lon, lat)

    def _line_label_records(self) -> list[tuple[str, str, float, float]]:
        """导出用的线路名称位置。只含用户拖过的。"""
        self._remember_line_label_overrides()
        return [(key, text, lon, lat) for (key, text), (lon, lat) in self._line_label_overrides.items()]

    def _serialize_deletable(self, item: QGraphicsItem) -> object | None:
        """删除前把对象收成可恢复的记录。"""
        if isinstance(item, UserMarkerItem):
            return ("marker", item.kind, item.pos().x(), item.pos().y())
        if isinstance(item, FreeTextItem):
            return ("text", item.toPlainText(), item.pos().x(), item.pos().y(), item.style)
        if isinstance(item, FactLineItem) and item.feature_id:
            return ("fact_line", item.feature_id)
        if isinstance(item, FactLabelItem) and item.feature_id:
            return ("fact_label", item.feature_id, item.style_key, item.text)
        if isinstance(item, PlaceMarkItem) and item.feature_id:
            return ("fact_place", item.feature_id)
        return None

    def _find_payload_item(self, payload: object) -> QGraphicsItem | None:
        """按序列化记录找到当前场景里的对象。"""
        if not isinstance(payload, tuple) or not payload:
            return None
        kind = payload[0]
        if kind == "marker" and len(payload) == 4:
            _tag, symbol, x, y = payload
            for item in self._user_markers:
                if item.kind == symbol and abs(item.pos().x() - float(x)) < 0.5 and abs(item.pos().y() - float(y)) < 0.5:
                    return item
        if kind == "text" and len(payload) == 5:
            _tag, text, x, y, _style = payload
            for item in self._free_texts:
                if item.toPlainText() == text and abs(item.pos().x() - float(x)) < 0.5 and abs(item.pos().y() - float(y)) < 0.5:
                    return item
        if kind == "fact_line" and len(payload) == 2 and self._fact_root is not None:
            feature_id = str(payload[1])
            for item in self._fact_root.childItems():
                if isinstance(item, FactLineItem) and item.feature_id == feature_id:
                    return item
        if kind == "fact_label" and len(payload) >= 2:
            feature_id = str(payload[1])
            for item in self._line_labels:
                if item.feature_id == feature_id:
                    return item
        if kind == "fact_place" and len(payload) == 2 and self._fact_root is not None:
            feature_id = str(payload[1])
            for item in self._fact_root.childItems():
                if isinstance(item, PlaceMarkItem) and item.feature_id == feature_id:
                    return item
        return None

    def _selectable_content_at(self, view_pos: QPointF) -> QGraphicsItem | None:
        """光标下可选中、但未必可拖的线路或地名。"""
        for item in self._items_at(view_pos):
            if isinstance(item, (FactLineItem, PlaceMarkItem)) and (
                item.flags() & QGraphicsItem.GraphicsItemFlag.ItemIsSelectable
            ):
                return item
        return None

    def _marker_records(self) -> list[tuple[str, float, float, str]]:
        """已摆设施的经纬度与标注 id。还没有视图时记不下来。"""
        if self._facts is None:
            return []
        records: list[tuple[str, float, float, str]] = []
        for item in self._user_markers:
            lon, lat = self._facts.view.pixel_to_lonlat(item.pos().x(), item.pos().y())
            records.append((item.kind, lon, lat, item.annotation_id))
        return records

    def _text_records(self) -> list[PlacedText]:
        width = self._image.width()
        height = self._image.height()
        if width <= 0 or height <= 0:
            return []
        return [
            PlacedText(item.toPlainText(), item.pos().x() / width, item.pos().y() / height, item.style)
            for item in self._free_texts
        ]

    def _restore_markers(self, records: list[tuple[str, float, float]] | list[tuple[str, float, float, str]]) -> None:
        if self._facts is None:
            return
        for record in records:
            kind, lon, lat = record[0], record[1], record[2]
            pin_id = record[3] if len(record) > 3 else ""
            x, y = self._facts.view.lonlat_to_pixel(lon, lat)
            item = self.place_marker(kind, QPointF(x, y), annotation_id=str(pin_id))
            if item is not None:
                self._apply_pin_labels()

    def _restore_texts(self, records: tuple[PlacedText, ...] | list[PlacedText]) -> None:
        width = self._image.width()
        height = self._image.height()
        if width <= 0 or height <= 0:
            return
        for item in records:
            self._add_text_item(item.text, QPointF(item.x * width, item.y * height), item.style)

    def _add_text_item(self, text: str, pos: QPointF, style: TextStyle) -> FreeTextItem:
        item = FreeTextItem(text, style)
        item.setPos(pos)
        self._scene.addItem(item)
        self._free_texts.append(item)
        return item

    def apply_prefs(self, prefs: MapExportPreviewPrefs) -> None:
        """套用上次记住的线条、图标、图例表和文字样式。不发出变更信号。"""
        decoded = decode_legend_cells(prefs.legend_cells)
        if decoded:
            self._legend_cells = clone_legend_cells(decoded)
        else:
            self._legend_cells = clone_legend_cells()
        self._styles = default_line_styles(self._legend_cells)
        for key, color, width in prefs.line_styles:
            style = self._styles.get(key)
            if style is None or width <= 0:
                continue
            self._styles[key] = replace(style, color=color, width=width)
        self._icons = {
            canonical_marker_kind(kind): path for kind, path in prefs.legend_icons if kind and path
        }
        self._labels = {
            canonical_marker_kind(kind): label.strip()
            for kind, label in prefs.legend_labels
            if kind and label.strip() and label.strip() != default_legend_label(
                canonical_marker_kind(kind),
                self._legend_cells,
            )
        }
        self._remembered_north = prefs.north_arrow_pos
        self._remembered_view = prefs.preview_view
        self._visible_line_keys = normalize_visible_line_keys(
            prefs.visible_line_keys,
            self._legend_cells,
        )
        self._text_style = prefs.text_style
        self._style_reference_width = prefs.reference_width
        self._legend.set_cells(self._shown_legend_cells())
        self._legend.set_styles(self._style_pairs())
        self._legend.set_icons(self._icons)
        self._legend.set_labels(self._labels)
        self._apply_line_visibility()

    def view_state(self) -> tuple[float, float, float] | None:
        """
        当前预览视图，按图幅尺寸比例存 ``(比例, 原点x比例, 原点y比例)``。

        存比例而不是像素，换个窗口尺寸再打开也能落到同一位置。
        用户没手动调过视图时返回 ``None``，仍按整图显示。
        """
        if not self.has_image() or not self._user_adjusted:
            return None
        width = max(self._image.width(), 1)
        height = max(self._image.height(), 1)
        return (
            float(self._scale),
            float(self._origin.x()) / width,
            float(self._origin.y()) / height,
        )

    def apply_view_state(self, state: tuple[float, float, float] | None) -> bool:
        """恢复上次的预览视图。状态不可用时保持整图。"""
        if state is None or not self.has_image():
            return False
        scale, origin_x, origin_y = state
        if scale <= 0:
            return False
        self._scale = float(scale)
        self._origin = QPointF(
            float(origin_x) * self._image.width(),
            float(origin_y) * self._image.height(),
        )
        self._user_adjusted = True
        self._sync_view()
        return True

    def replace_legend_cells(
        self,
        cells: list[LegendCell] | tuple[LegendCell, ...],
        *,
        record_undo: bool = True,
    ) -> None:
        """整表替换图例。撤销命令内部关掉 ``record_undo``。"""
        new_cells = clone_legend_cells(cells)
        if record_undo and new_cells != self._legend_cells:
            self._undo.push(LegendCellsCommand(self, list(self._legend_cells), new_cells))
            return
        self._apply_legend_cells(new_cells)

    def append_legend_cell(self, cell: LegendCell, *, record_undo: bool = True) -> None:
        """在表末追加一格。"""
        if record_undo:
            self._undo.push(AddLegendCellCommand(self, cell))
            return
        cells = list(self._legend_cells)
        cells.append(cell)
        self._apply_legend_cells(cells)

    def remove_legend_cell(self, cell: LegendCell) -> None:
        """删掉一格图例；对应自定义样式/图标一并清掉。"""
        identity = cell_identity(cell)
        new_cells = [item for item in self._legend_cells if cell_identity(item) != identity]
        if len(new_cells) == len(self._legend_cells):
            return
        self.replace_legend_cells(new_cells)

    def reset_legend_cells(self) -> None:
        """恢复内置图例表。"""
        self.replace_legend_cells(LEGEND_CELLS, record_undo=True)

    def _apply_legend_cells(self, cells: list[LegendCell]) -> None:
        """真正换表，并同步线条样式字典与图例层。"""
        old_keys = {item.style_key for item in self._legend_cells if item.role == "line" and item.style_key}
        was_showing_railway = "railway" in self._visible_line_keys
        self._legend_cells = clone_legend_cells(cells)
        kept = default_line_styles(self._legend_cells)
        for key, style in self._styles.items():
            if key in kept:
                kept[key] = replace(kept[key], color=style.color, width=style.width)
        self._styles = kept
        new_keys = set(kept)
        visible = {key for key in self._visible_line_keys if key in new_keys}
        visible.update(new_keys - old_keys)
        if was_showing_railway:
            visible.add("railway")
        self._visible_line_keys = frozenset(visible) if visible else normalize_visible_line_keys(
            None,
            self._legend_cells,
        )
        known_kinds = {
            item.kind
            for item in self._legend_cells
            if item.role in {"marker", "place", "north"}
        }
        self._icons = {kind: path for kind, path in self._icons.items() if kind in known_kinds}
        self._labels = {kind: label for kind, label in self._labels.items() if kind in known_kinds}
        if not self._image.isNull():
            anchors = self._moved_anchors()
            self._sync_layers(anchors)
        else:
            self._legend.set_cells(self._shown_legend_cells())
            self._legend.set_styles(self._style_pairs())
            self._legend.set_icons(self._icons)
            self._legend.set_labels(self._labels)
            self._north.setVisible(legend_includes_north(self._legend_cells))
        self._apply_line_styles()
        self._commit_session_legend()
        self.edits_changed.emit()

    def bind_session(self, session) -> None:  # noqa: ANN001
        """图幅图例改读共用会话。左侧图例改了，这里跟着换。"""
        self._session = session
        if session is not None:
            self.apply_session()

    def apply_session(self) -> None:
        """把会话里的图例表、名称、图标、尺寸和线型套到图幅上。"""
        session = self._session
        if session is None:
            return
        self._applying_session = True
        try:
            self.replace_legend_cells(session.legend_cells, record_undo=False)
            from fx.features.map.presentation.drawing import default_symbol_library

            library = default_symbol_library()
            kinds = {
                canonical_marker_kind(cell.kind)
                for cell in session.legend_cells
                if cell.role in {"marker", "place", "north"}
            }
            kinds.update(canonical_marker_kind(kind) for kind in session.labels)
            kinds.update(canonical_marker_kind(kind) for kind in session.icons)
            kinds.update(canonical_marker_kind(kind) for kind in session.sizes)
            for kind in kinds:
                symbol = library.fallback(kind)
                label = session.labels.get(kind, symbol.label)
                path = session.icons[kind] if kind in session.icons else (symbol.image_path or "")
                self.set_legend_symbol(kind, label, path, record_undo=False)
            for key, (color, width) in session.line_styles.items():
                self.set_line_style(key, color, width, record_undo=False)
            self.set_visible_line_keys(session.visible_line_keys)
            self.set_visible_place_keys(session.visible_place_keys)
            self.set_name_visibility(session.name_visibility())
            self._refresh_pin_symbol_sizes()
        finally:
            self._applying_session = False

    def _marker_size_for(self, kind: str) -> float:
        """这一类设施在图面上的图标边长。图例里调过就按调过的值。"""
        session = self._session
        if session is not None:
            size = session.sizes.get(canonical_marker_kind(kind))
            if size:
                return float(size)
        return MARKER_SIZE

    def _refresh_pin_symbol_sizes(self) -> None:
        """符号库尺寸变了，已摆在图上的图钉要按新尺寸重画。"""
        if not self._user_markers:
            return
        for item in self._user_markers:
            item.set_symbol_size(self._marker_size_for(item.kind))

    def commit_session_legend(self) -> None:
        """给预览页补写图例。图幅自己改完也会走同一处。"""
        self._commit_session_legend()

    def _commit_session_legend(self) -> None:
        """图幅上改过的图例写回会话。套用会话时不再写回去，避免来回刷新。"""
        session = self._session
        if session is None or self._applying_session:
            return
        self._applying_session = True
        try:
            session.replace_cells(self._legend_cells)
            canvas_labels = dict(self._labels)
            canvas_icons = dict(self._icons)
            for kind, label in canvas_labels.items():
                session.set_label(kind, label)
            for kind in list(session.labels):
                if kind not in canvas_labels:
                    session.set_label(
                        kind,
                        default_legend_label(kind, session.legend_cells) or kind,
                    )
            for kind, path in canvas_icons.items():
                session.set_icon(kind, path)
            for kind in list(session.icons):
                if kind not in canvas_icons:
                    session.set_icon(kind, "")
            defaults = default_line_styles(self._legend_cells)
            overrides: dict[str, tuple[str, float]] = {}
            for key, style in self._styles.items():
                fallback = defaults.get(key)
                if fallback is not None and fallback.color == style.color and fallback.width == style.width:
                    continue
                overrides[key] = (style.color, style.width)
            session.replace_line_styles(overrides)
        finally:
            self._applying_session = False

    def _add_legend_cell_dialog(self) -> None:
        """弹出对话框新增一格图例。"""
        dialog = AddLegendCellDialog(self, self._legend_cells)
        if dialog.exec() != QDialog.DialogCode.Accepted:
            return
        cell = dialog.cell()
        if cell is None:
            return
        self.append_legend_cell(cell)

    def set_legend_symbol(
        self,
        kind: str,
        label: str,
        path: str,
        *,
        record_undo: bool = True,
    ) -> None:
        """改非线条图例的名称和图标。空路径恢复内置图形；名称与默认相同时不单独记。"""
        text = label.strip() or default_legend_label(kind, self._legend_cells) or kind
        old_label = self._labels.get(kind, default_legend_label(kind, self._legend_cells) or kind)
        old_path = self._icons.get(kind, "")
        if record_undo and (text != old_label or path != old_path):
            self._undo.push(LegendSymbolCommand(self, kind, old_label, old_path, text, path))
            return
        # 同步写回格子上的显示名，增删改后导出与预览一致。
        updated = False
        new_cells: list[LegendCell] = []
        for cell in self._legend_cells:
            if cell.kind == kind and cell.role in {"marker", "place"}:
                if cell.label != text:
                    new_cells.append(replace(cell, label=text))
                    updated = True
                    continue
            new_cells.append(cell)
        if updated:
            self._legend_cells = new_cells
            self._legend.set_cells(self._shown_legend_cells())
        if text == default_legend_label(kind, LEGEND_CELLS):
            self._labels.pop(kind, None)
        else:
            self._labels[kind] = text
        if path:
            self._icons[kind] = path
        else:
            self._icons.pop(kind, None)
        self._legend.set_labels(self._labels)
        self._refresh_custom_icons()
        self._commit_session_legend()
        self.edits_changed.emit()

    def _edit_legend_symbol(self, cell: LegendCell) -> None:
        """打开应用内对话框，改名称并选图标。"""
        current_label = self._labels.get(cell.kind, cell.label)
        current_icon = self._icons.get(cell.kind, "")
        dialog = LegendSymbolDialog(self, cell, current_label, current_icon)
        if dialog.exec() != QDialog.DialogCode.Accepted:
            return
        label, path = dialog.values()
        self.set_legend_symbol(cell.kind, label, path)

    def _edit_text_item(self, item: FreeTextItem) -> None:
        """改已有文字的内容和字体样式。"""
        dialog = _TextStyleDialog(self, item.toPlainText() or "文字", item.style)
        if dialog.exec() != QDialog.DialogCode.Accepted:
            return
        text, style = dialog.values()
        self._undo.push(
            EditTextCommand(self, item, item.toPlainText() or "文字", item.style, text, style)
        )

    def apply_text_item(
        self,
        item: object,
        text: str,
        style: TextStyle,
        *,
        record_undo: bool = True,
    ) -> None:
        """改一段已有文字。撤销命令内部关掉 ``record_undo``。"""
        if not isinstance(item, FreeTextItem):
            return
        if record_undo:
            self._undo.push(EditTextCommand(self, item, item.toPlainText() or "文字", item.style, text, style))
            return
        item.apply(text, style)
        self._text_style = style
        self.edits_changed.emit()

    def discard_user_item(self, item: object) -> None:
        """删掉一个设施或文字（撤销栈调用）。"""
        if isinstance(item, QGraphicsItem):
            self._discard_user_item(item)

    def remove_payloads(self, payloads: list[object]) -> None:
        """按序列化记录删掉对象。"""
        need_rebuild = False
        for payload in payloads:
            if not isinstance(payload, tuple) or not payload:
                continue
            kind = payload[0]
            if kind == "fact_line" and len(payload) == 2:
                feature_id = str(payload[1])
                self._hidden_feature_ids.add(feature_id)
                self._hidden_label_ids.discard(feature_id)
                need_rebuild = True
                continue
            if kind == "fact_label" and len(payload) >= 2:
                feature_id = str(payload[1])
                self._hidden_label_ids.add(feature_id)
                need_rebuild = True
                continue
            if kind == "fact_place" and len(payload) == 2:
                self._hidden_feature_ids.add(str(payload[1]))
                need_rebuild = True
                continue
            item = self._find_payload_item(payload)
            if item is not None:
                self._discard_user_item(item)
        if need_rebuild:
            self._rebuild_facts()
            self.edits_changed.emit()

    def restore_removed(self, payloads: list[object]) -> None:
        """撤销删除时按记录放回。"""
        need_rebuild = False
        for payload in payloads:
            if not isinstance(payload, tuple) or not payload:
                continue
            kind = payload[0]
            if kind == "marker" and len(payload) == 4:
                _tag, symbol, x, y = payload
                self.place_marker(str(symbol), QPointF(float(x), float(y)), record_undo=False)
            elif kind == "text" and len(payload) == 5:
                _tag, text, x, y, style = payload
                if isinstance(style, TextStyle):
                    self.add_text_at(str(text), QPointF(float(x), float(y)), style, record_undo=False)
            elif kind == "fact_line" and len(payload) == 2:
                self._hidden_feature_ids.discard(str(payload[1]))
                need_rebuild = True
            elif kind == "fact_label" and len(payload) >= 2:
                self._hidden_label_ids.discard(str(payload[1]))
                need_rebuild = True
            elif kind == "fact_place" and len(payload) == 2:
                self._hidden_feature_ids.discard(str(payload[1]))
                need_rebuild = True
        if need_rebuild:
            self._rebuild_facts()
            self.edits_changed.emit()

    def _text_at(self, view_pos: QPointF) -> FreeTextItem | None:
        for item in self._items_at(view_pos):
            if isinstance(item, FreeTextItem):
                return item
        return None

    def _refresh_custom_icons(self) -> None:
        """把当前图标套到图例、地名和已经放下的设施上。"""
        self._legend.set_icons(self._icons)
        if self._fact_root is not None:
            for item in self._fact_root.childItems():
                if isinstance(item, PlaceMarkItem):
                    item.set_image(self._icons.get(item.kind, ""))
        for marker in self._user_markers:
            marker.set_image(self._icons.get(marker.kind, ""))
        if self._ghost is not None:
            self._ghost.set_image(self._icons.get(self._ghost.kind, ""))

    def _remove_user_items(self) -> None:
        self._clear_ghost()
        for item in self._user_markers + self._free_texts:
            self._scene.removeItem(item)
        self._user_markers.clear()
        self._free_texts.clear()

    def _discard_user_item(self, item: QGraphicsItem) -> None:
        self._scene.removeItem(item)
        if isinstance(item, UserMarkerItem) and item in self._user_markers:
            self._user_markers.remove(item)
            if not self._suppress_marker_signal:
                self.markers_changed.emit()
        if isinstance(item, FreeTextItem) and item in self._free_texts:
            self._free_texts.remove(item)

    def dragEnterEvent(self, event) -> None:  # noqa: ANN001, N802
        from fx.features.map.presentation.widgets.symbol_palette import SYMBOL_MIME_TYPE

        if event.mimeData().hasFormat(SYMBOL_MIME_TYPE) and self.has_image():
            event.acceptProposedAction()
            return
        super().dragEnterEvent(event)

    def dragMoveEvent(self, event) -> None:  # noqa: ANN001, N802
        from fx.features.map.presentation.widgets.symbol_palette import SYMBOL_MIME_TYPE

        if event.mimeData().hasFormat(SYMBOL_MIME_TYPE) and self.has_image():
            event.acceptProposedAction()
            return
        super().dragMoveEvent(event)

    def dropEvent(self, event) -> None:  # noqa: ANN001, N802
        from fx.features.map.presentation.widgets.symbol_palette import SYMBOL_MIME_TYPE

        if not event.mimeData().hasFormat(SYMBOL_MIME_TYPE) or not self.has_image():
            super().dropEvent(event)
            return
        key = bytes(event.mimeData().data(SYMBOL_MIME_TYPE)).decode("utf-8")
        scene_pos = self.mapToScene(event.position().toPoint())
        if key and self.place_marker(key, scene_pos) is not None:
            event.acceptProposedAction()
            return
        super().dropEvent(event)


class _TextStyleDialog(QDialog):
    """设置一段自由文字的内容和常见样式。"""

    def __init__(self, parent: QWidget, text: str, style: TextStyle) -> None:
        super().__init__(parent)
        self.setWindowTitle("文字样式")
        self._color = QColor(style.color)
        form = QFormLayout(self)
        self._text = QPlainTextEdit(self)
        self._text.setPlainText(text)
        self._text.setFixedHeight(72)
        form.addRow("文字", self._text)
        self._family = QFontComboBox(self)
        self._family.setCurrentFont(QFont(style.family))
        form.addRow("字体", self._family)
        self._size = QSpinBox(self)
        self._size.setRange(8, 96)
        self._size.setValue(max(8, style.pixel_size))
        form.addRow("字号", self._size)
        flags = QHBoxLayout()
        self._bold = QCheckBox("粗体", self)
        self._bold.setChecked(style.bold)
        self._italic = QCheckBox("斜体", self)
        self._italic.setChecked(style.italic)
        flags.addWidget(self._bold)
        flags.addWidget(self._italic)
        flags.addStretch(1)
        form.addRow("字形", flags)
        self._swatch = QPushButton(self)
        self._swatch.clicked.connect(self._pick_color)
        self._apply_swatch()
        form.addRow("颜色", self._swatch)
        buttons = QDialogButtonBox(
            QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel,
            self,
        )
        buttons.accepted.connect(self.accept)
        buttons.rejected.connect(self.reject)
        form.addRow(buttons)

    def values(self) -> tuple[str, TextStyle]:
        """用户确认后的文字和样式。空白时仍保留一个“文字”，避免放下空对象。"""
        text = self._text.toPlainText().strip() or "文字"
        family = self._family.currentFont().family() or "Microsoft YaHei"
        return text, TextStyle(family, int(self._size.value()), self._bold.isChecked(), self._italic.isChecked(), self._color.name())

    def _pick_color(self) -> None:
        picked = QColorDialog.getColor(self._color, self, "选择颜色")
        if picked.isValid():
            self._color = picked
            self._apply_swatch()

    def _apply_swatch(self) -> None:
        pixmap = QPixmap(48, 18)
        pixmap.fill(self._color)
        self._swatch.setIcon(QIcon(pixmap))
        self._swatch.setText(self._color.name())


_AddLegendCellDialog = AddLegendCellDialog
_LegendSymbolDialog = LegendSymbolDialog
