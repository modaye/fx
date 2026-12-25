"""画布上的标注交互：落点、选中、拖动、框选、量距、画线。

## 为什么单独成一个类

``OvitalMapCanvas`` 已经有一万行的职责（投影、抽稀、瓦片、命中测试、位图缓存）。
再往里塞拖放、拖动、框选，改一处就得读全文。这里把标注交互收成一个对象，
画布只在相应事件里转发一句，两边都好维护。

## 坐标约定

* 对外一律用**经纬度**（WGS84）。写进 KML 的就是这个。
* 内部判定命中和拖动时用**屏幕像素**，因为"离光标多近"本来就是屏幕概念。
* 指北针属于导出图例/图幅排版，不在实时画布上放置或绘制。

## 交互模式

* ``VIEW``：平移、缩放；点中图钉可拖动，点中折线可选中。
* ``SELECT``：拖出矩形选框，交出世界范围用于导出。
* ``MEASURE``：连续点击量折线距离（大地线），不落库。
* ``DRAW_LINE``：连续点击画折线，双击 / Enter / 右键结束并落库。
* ``DRAW_CURVE``：连续点击控制点，落库时收成平滑曲线。
* ``PLACE_PIN``：单击落当前符号；可连续落点直至 Esc。
"""

from __future__ import annotations

from dataclasses import dataclass
from enum import Enum

from PySide6.QtCore import QObject, QPointF, QRectF, Qt, Signal
from PySide6.QtGui import QColor, QFont, QFontMetrics, QPainter, QPen

from dataclasses import replace

from fx.features.map.infrastructure.map_annotations.curves import smooth_curve
from fx.features.map.infrastructure.map_annotations.geodesy import format_distance_m, path_length_m
from fx.features.map.infrastructure.map_annotations.model import (
    AnnotationDocument,
    LineAnnotation,
    PinAnnotation,
    SymbolDefinition,
    new_annotation_id,
)
from fx.features.map.infrastructure.map_annotations.symbols import SymbolLibrary
from fx.features.map.drawing.annotation_painter import length_label_rect, paint_lines, paint_pins

__all__ = ["AnnotationController", "InteractionMode"]

#: 判定"点中了图钉"的屏幕半径（像素）。比图标略大，容错更好按。
_HIT_RADIUS_PX = 22.0
#: 判定"开始拖动"的最小位移（像素）。太小会把单击误判成拖动。
_DRAG_THRESHOLD_PX = 4.0
#: 折线命中容差（像素）。
_LINE_HIT_PX = 8.0
#: 框选边和角的拖动命中宽度（像素）。
_RESIZE_HANDLE_PX = 8.0
#: 拖边后选框至少保留的边长（像素）。
_MIN_SELECTION_PX = 8.0
#: 连续顶点去重：经纬度差小于此值视为同一点（防双击末点重复）。
_VERTEX_DEDUP_DEG = 1e-7


class InteractionMode(Enum):
    """画布的交互模式。"""

    VIEW = "view"
    """平移、缩放、选择。默认。"""

    SELECT = "select"
    """拖出矩形选框，用于导出该区域。"""

    MEASURE = "measure"
    """连续点击量折线距离，结果只进状态栏与临时叠层。"""

    DRAW_LINE = "draw_line"
    """连续点击画折线，双击 / Enter / 右键结束。"""

    DRAW_CURVE = "draw_curve"
    """连续点击控制点，落库时收成平滑曲线。"""

    PLACE_PIN = "place_pin"
    """单击落点标记。"""


@dataclass(slots=True)
class SelectionRect:
    """一个框选结果，世界坐标 ``(west, south, east, north)``，单位墨卡托米。"""

    bounds: tuple[float, float, float, float]
    corners: tuple[tuple[float, float], ...] = ()
    """屏幕矩形四角投到墨卡托后的点。走廊放平时用它裁斜框。"""

    @property
    def is_valid(self) -> bool:
        """宽高都大于 0 才算有效选区。只点一下不算。"""
        west, south, east, north = self.bounds
        return east > west and north > south


class AnnotationController(QObject):
    """
    管理一个画布上的标注交互状态。

    由画布创建并持有；画布在事件里转发，本类负责改数据并让画布重绘。
    """

    changed = Signal()
    """标注数据发生变化（新增、移动、删除）。页签据此标记"未保存"。"""

    selection_changed = Signal(str)
    """选中项变化，携带标注 id。空串表示取消选中。"""

    rename_requested = Signal(str)
    """双击图钉，请页签弹出改名。携带图钉 id。"""

    line_edit_requested = Signal(str)
    """双击折线或长度标注，请画布弹出线条样式。携带折线 id。"""

    region_selected = Signal(object)
    """框选完成，携带 :class:`SelectionRect`。"""

    status_message = Signal(str)
    """需要写到状态栏的短句（量距结果、操作提示）。"""

    mode_changed = Signal(object)
    """交互模式切换，携带 :class:`InteractionMode`。画布与工具条据此同步。"""

    def __init__(self, canvas, projector, unprojector, parent=None) -> None:
        """
        参数:
            canvas: 承载它的画布。只用 ``update`` / ``width`` / ``height`` / 坐标变换。
            projector: ``(经度, 纬度) -> (墨卡托 x, 墨卡托 y)``。
            unprojector: ``(墨卡托 x, 墨卡托 y) -> (经度, 纬度)``。
            parent: Qt 父对象，通常传画布。
        """
        super().__init__(parent)
        self._canvas = canvas
        self._project = projector
        self._unproject = unprojector
        self._document = AnnotationDocument()
        self._library: SymbolLibrary | None = None
        self._mode = InteractionMode.VIEW
        self._selected_id = ""
        self._place_symbol_key = "marker"
        self._dragging_id = ""
        self._drag_start = QPointF()
        self._drag_moved = False
        self._drag_origin: QPointF | None = None
        self._select_start: QPointF | None = None
        self._select_current: QPointF | None = None
        self._last_selection: SelectionRect | None = None
        self._committed_corners: tuple[tuple[float, float], ...] | None = None
        self._resize_handle = ""
        self._resize_rect: QRectF | None = None
        self._measure_vertices: list[tuple[float, float]] = []
        self._draft_vertices: list[tuple[float, float]] = []
        self._draft_cursor: QPointF | None = None
        self._draft_curve = False
        self._tools_enabled = True
        self._name_visibility = None
        self._show_lengths = True

    # ------------------------------------------------------------- 状态

    @property
    def document(self) -> AnnotationDocument:
        """当前标注文档。"""
        return self._document

    @property
    def mode(self) -> InteractionMode:
        """当前交互模式。"""
        return self._mode

    @property
    def selected_id(self) -> str:
        """当前选中的标注 id。"""
        return self._selected_id

    @property
    def is_selecting(self) -> bool:
        """是否正在拖框选。画布据此停用位图缓存，让虚线跟手。"""
        return self._select_start is not None or bool(self._resize_handle)

    @property
    def is_transient_drawing(self) -> bool:
        """量距 / 画线草稿进行中，需要禁用位图缓存。"""
        return bool(self._measure_vertices) or bool(self._draft_vertices)

    def set_tools_enabled(self, enabled: bool) -> None:
        """场景规则关闭时禁止编辑类操作；已有标注仍可显示。"""
        self._tools_enabled = bool(enabled)
        if not enabled and self._mode is not InteractionMode.VIEW:
            self.set_mode(InteractionMode.VIEW)

    def set_show_lengths(self, visible: bool) -> None:
        """总开关：关掉后所有手绘线都不写里程。"""
        visible = bool(visible)
        if self._show_lengths == visible:
            return
        self._show_lengths = visible
        self._repaint()

    @property
    def tools_enabled(self) -> bool:
        """当前是否允许改标注。"""
        return self._tools_enabled

    def set_place_symbol(self, symbol_key: str) -> None:
        """设定「落点标记」使用的符号 key。"""
        key = (symbol_key or "").strip()
        if key:
            self._place_symbol_key = key

    def set_mode(self, mode: InteractionMode) -> None:
        """切换交互模式。切走时清掉未完成的选框 / 量距 / 草稿。"""
        if not self._tools_enabled and mode is not InteractionMode.VIEW:
            self.status_message.emit("当前文件夹未启用奥维图上工具（需「总平面图」场景）。")
            return
        if self._mode is mode:
            return
        self._mode = mode
        self._select_start = None
        self._select_current = None
        self._resize_handle = ""
        self._resize_rect = None
        if mode is not InteractionMode.SELECT:
            self._committed_corners = None
        self._measure_vertices.clear()
        self._draft_vertices.clear()
        self._draft_cursor = None
        self._draft_curve = mode is InteractionMode.DRAW_CURVE
        self.mode_changed.emit(mode)
        self._repaint()

    def set_library(self, library: SymbolLibrary) -> None:
        """绑定符号库。落点与绘制都要靠它解析图标。"""
        self._library = library
        self._repaint()

    def set_document(self, document: AnnotationDocument, *, notify: bool = False) -> None:
        """
        换成另一份标注文档。

        参数:
            document: 新文档。
            notify: 是否发出 ``changed``。从文件读入时不发——
                刚打开就被标记"未保存"会让用户以为丢了什么。
        """
        self._document = document
        self._selected_id = ""
        if notify:
            self.changed.emit()
        self._repaint()

    def clear(self) -> None:
        """清空全部标注（换文件时用）。"""
        self._document = AnnotationDocument()
        self._selected_id = ""
        self._repaint()

    # ------------------------------------------------------------- 重绘

    def _repaint(self) -> None:
        """
        让画布重画。

        **必须同时失效位图缓存**：画布静止时贴的是缓存的整幅位图，只调 ``update()``
        会把旧图再贴一遍，新加的图钉根本不会出现。这是实测踩到的坑——
        导出图上有图标、屏幕上没有，排查了很久。
        """
        invalidate = getattr(self._canvas, "_invalidate_cache", None)
        if callable(invalidate):
            invalidate()
        self._canvas.update()

    # ------------------------------------------------------------- 增删改

    def add_pin(self, symbol_key: str, *, screen: QPointF | None = None) -> PinAnnotation | None:
        """
        在屏幕上某点落一个图钉。

        参数:
            symbol_key: 符号 key。
            screen: 屏幕坐标。``None`` 时落在视口中心——面板双击走这条路。

        返回:
            新建的图钉。没有符号库或坐标转换失败时返回 ``None``。
        """
        if not self._tools_enabled or self._library is None:
            return None
        anchor = screen if screen is not None else QPointF(self._canvas.width() / 2, self._canvas.height() / 2)
        world = self._canvas.screen_to_world(anchor.x(), anchor.y())
        lon, lat = self._unproject(*world)
        symbol = self._library.fallback(symbol_key)
        pin = PinAnnotation(
            id=new_annotation_id(),
            symbol_key=symbol.key,
            lon=lon,
            lat=lat,
            label=symbol.label,
            show_label=True,
        )
        self._document.pins.append(pin)
        self._selected_id = pin.id
        self.selection_changed.emit(pin.id)
        self.changed.emit()
        self._repaint()
        return pin

    def add_pin_at(self, symbol_key: str, lon: float, lat: float) -> PinAnnotation | None:
        """
        在指定经纬度落一个图钉。出图页把图幅像素换回坐标后走这条路。

        参数:
            symbol_key: 符号 key。
            lon: 经度。
            lat: 纬度。

        返回:
            新建的图钉。工具关闭或没有符号库时返回 ``None``。
        """
        if not self._tools_enabled or self._library is None:
            return None
        symbol = self._library.fallback(symbol_key)
        pin = PinAnnotation(
            id=new_annotation_id(),
            symbol_key=symbol.key,
            lon=lon,
            lat=lat,
            label=symbol.label,
            show_label=True,
        )
        self._document.pins.append(pin)
        self._selected_id = pin.id
        self.selection_changed.emit(pin.id)
        self.changed.emit()
        self._repaint()
        return pin

    def move_pin(self, pin_id: str, lon: float, lat: float) -> bool:
        """把已有图钉挪到新的经纬度。"""
        if not self._tools_enabled:
            return False
        pin = self._document.find_pin(pin_id)
        if pin is None:
            return False
        self._document.replace_pin(replace(pin, lon=lon, lat=lat))
        self.changed.emit()
        self._repaint()
        return True

    def remove_pin(self, pin_id: str) -> bool:
        """按 id 删除一个图钉。"""
        if not self._tools_enabled:
            return False
        if not self._document.remove(pin_id):
            return False
        if self._selected_id == pin_id:
            self._selected_id = ""
            self.selection_changed.emit("")
        self.changed.emit()
        self._repaint()
        return True

    def remove_selected(self) -> bool:
        """删除当前选中的标注。删掉了返回 ``True``。"""
        if not self._tools_enabled or not self._selected_id:
            return False
        removed = self._document.remove(self._selected_id)
        if removed:
            self._selected_id = ""
            self.selection_changed.emit("")
            self.changed.emit()
            self._repaint()
        return removed

    def set_name_visibility(self, visibility) -> None:  # noqa: ANN001
        """名称树改了设施名称总开关后，画布按这一份决定写不写图钉名字。"""
        self._name_visibility = visibility
        self._repaint()

    def set_pin_show_label(self, pin_id: str, visible: bool) -> bool:
        """打开或关掉一枚图钉的名称。名称树勾选走这里，保存时仍写进 KML。"""
        pin = self._document.find_pin(pin_id)
        if pin is None or pin.show_label == visible:
            return False
        self._document.replace_pin(replace(pin, show_label=visible))
        self.changed.emit()
        self._repaint()
        return True

    def set_all_pin_labels_visible(self, visible: bool) -> bool:
        """整组打开或关掉设施名称。"""
        changed = False
        for pin in list(self._document.pins):
            if pin.show_label == visible:
                continue
            self._document.replace_pin(replace(pin, show_label=visible))
            changed = True
        if not changed:
            return False
        self.changed.emit()
        self._repaint()
        return True

    def rename_selected(self, label: str) -> bool:
        """改当前选中图钉的名称。"""
        if not self._tools_enabled:
            return False
        pin = self._document.find_pin(self._selected_id)
        if pin is None:
            return False
        self._document.replace_pin(replace(pin, label=label))
        self.changed.emit()
        self._repaint()
        return True

    def replace_line(self, line: LineAnnotation) -> bool:
        """改一条已有折线的样式或长度开关。"""
        if not self._tools_enabled or self._document.find_line(line.id) is None:
            return False
        self._document.replace_line(line)
        self.changed.emit()
        self._repaint()
        return True

    def set_line_visible(self, line_id: str, visible: bool) -> bool:
        """名称树开关一条手绘线。工具关掉时仍允许改图层显隐。"""
        line = self._document.find_line(line_id)
        if line is None or line.visible is visible:
            return False
        self._document.replace_line(replace(line, visible=visible))
        self.changed.emit()
        self._repaint()
        return True

    def set_lines_visible(self, visible: bool) -> None:
        """整组打开或关掉手绘线。"""
        changed = False
        for line in list(self._document.lines):
            if line.visible is visible:
                continue
            self._document.replace_line(replace(line, visible=visible))
            changed = True
        if changed:
            self.changed.emit()
            self._repaint()

    def remove_annotation(self, annotation_id: str) -> bool:
        """按 id 删除图钉、折线或说明框。"""
        if not self._tools_enabled or not annotation_id:
            return False
        removed = self._document.remove(annotation_id)
        if not removed:
            return False
        if self._selected_id == annotation_id:
            self._selected_id = ""
            self.selection_changed.emit("")
        self.changed.emit()
        self._repaint()
        return True

    def restyle_selected_pin(self, symbol_key: str) -> bool:
        """把当前选中的图钉改成另一种符号。没选中图钉时返回 ``False``。"""
        if not self._tools_enabled or self._library is None:
            return False
        pin = self._document.find_pin(self._selected_id)
        if pin is None:
            return False
        symbol = self._library.fallback(symbol_key)
        label = pin.label if pin.label and pin.label != self._library.fallback(pin.symbol_key).label else symbol.label
        self._document.replace_pin(replace(pin, symbol_key=symbol.key, label=label))
        self.changed.emit()
        self._repaint()
        return True

    def commit_pending_draft(self) -> bool:
        """保存前把未结束的画线草稿落库。没有可提交的草稿时返回 ``False``。"""
        if self._mode not in {InteractionMode.DRAW_LINE, InteractionMode.DRAW_CURVE}:
            return False
        if len(self._draft_vertices) < 2:
            return False
        self._commit_draft_line()
        return True

    def select(self, annotation_id: str) -> None:
        """按 id 选中，不触发 ``changed``（选中不是修改）。"""
        if self._selected_id == annotation_id:
            return
        self._selected_id = annotation_id
        self.selection_changed.emit(annotation_id)
        self._repaint()

    # ------------------------------------------------------------- 命中

    def _symbol(self, key: str) -> SymbolDefinition:
        """解析符号。没有符号库时给个占位，保证能算命中区域。"""
        if self._library is None:
            return SymbolDefinition(key=key, label=key, icon="marker")
        return self._library.fallback(key)

    def hit_test(self, screen: QPointF) -> str:
        """
        屏幕上某点命中了哪个图钉或折线。

        从后往前测——后加的画在上层，点选也该优先命中它。
        """
        for pin in reversed(self._document.pins):
            center = self._screen_of(pin)
            if center is None:
                continue
            symbol = self._symbol(pin.symbol_key)
            radius = max(_HIT_RADIUS_PX, symbol.size_px * 0.7)
            if (center.x() - screen.x()) ** 2 + (center.y() - screen.y()) ** 2 <= radius * radius:
                return pin.id
        for line in reversed(self._document.lines):
            if self._hit_length_label(line, screen) or self._hit_line(line, screen):
                return line.id
        return ""

    def _hit_line(self, line: LineAnnotation, screen: QPointF) -> bool:
        """折线是否落在光标附近。"""
        pts = [self._projected_screen(lon, lat) for lon, lat in line.vertices]
        pts = [p for p in pts if p is not None]
        if len(pts) < 2:
            return False
        thresh2 = _LINE_HIT_PX * _LINE_HIT_PX
        for index in range(1, len(pts)):
            if _point_seg_dist2(screen, pts[index - 1], pts[index]) <= thresh2:
                return True
        return False

    def _hit_length_label(self, line: LineAnnotation, screen: QPointF) -> bool:
        """长度文字是否落在光标下。关掉长度后这块区域不再命中。"""
        if not self._show_lengths or not line.show_length or not line.is_valid:
            return False
        pts = [self._projected_screen(lon, lat) for lon, lat in line.vertices]
        pts = [p for p in pts if p is not None]
        if len(pts) < 2:
            return False
        mid = pts[len(pts) // 2]
        rect = length_label_rect(mid, format_distance_m(path_length_m(line.vertices)), 1.0)
        return rect.adjusted(-2, -2, 2, 2).contains(screen)

    def _screen_of(self, pin: PinAnnotation) -> QPointF | None:
        """图钉中心在屏幕上的位置。"""
        try:
            x, y = self._project(pin.lon, pin.lat)
        except Exception:  # noqa: BLE001 - 坏坐标不该让交互崩掉
            return None
        return self._canvas.world_to_screen(x, y)

    def _lonlat_at(self, screen: QPointF) -> tuple[float, float] | None:
        """屏幕点 → 经纬度。失败返回 ``None``。"""
        try:
            world = self._canvas.screen_to_world(screen.x(), screen.y())
            return self._unproject(*world)
        except Exception:  # noqa: BLE001
            return None

    # ------------------------------------------------------------- 事件

    def handle_press(self, screen: QPointF, *, shift: bool = False) -> bool:
        """
        左键按下。返回 ``True`` 表示"已被标注层处理，不要再平移地图"。

        框选 / 量距 / 画线 / 落点模式下始终自己处理；查看模式下只有点中标注才拦截。
        """
        del shift  # 预留多选
        if self._mode is InteractionMode.SELECT:
            handle = self._hit_resize_handle(screen)
            if handle:
                self._resize_handle = handle
                self._resize_rect = self.committed_screen_rect()
                self._select_start = None
                self._select_current = None
                self._repaint()
                return True
            # 框选时点中已有设施，先选中它，方便拖动和删除。空白处才重新拉框。
            if self._press_existing_pin(screen):
                return True
            self._committed_corners = None
            self._select_start = QPointF(screen)
            self._select_current = QPointF(screen)
            return True

        if self._mode is InteractionMode.MEASURE:
            return self._press_measure(screen)

        if self._mode in {InteractionMode.DRAW_LINE, InteractionMode.DRAW_CURVE}:
            return self._press_draw_line(screen)

        if self._mode is InteractionMode.PLACE_PIN:
            # 落点模式下点中已有图钉是在改它，不是再叠一枚同样的设施。
            if self._press_existing_pin(screen):
                return True
            if self.add_pin(self._place_symbol_key, screen=screen) is not None:
                return True
            return False

        hit = self.hit_test(screen)
        if not hit:
            if self._selected_id:
                self._selected_id = ""
                self.selection_changed.emit("")
                self._repaint()
            return False

        self._select_annotation(hit, screen)
        return True

    def _press_existing_pin(self, screen: QPointF) -> bool:
        """点中已有图钉时选中并准备拖动。没命中返回 ``False``。"""
        hit = self.hit_test(screen)
        if not hit or self._document.find_pin(hit) is None:
            return False
        self._select_annotation(hit, screen)
        return True

    def _select_annotation(self, hit: str, screen: QPointF) -> None:
        """选中图钉或折线。图钉在工具开启时可以接着拖。"""
        self._selected_id = hit
        self.selection_changed.emit(hit)
        # 只有图钉可拖；折线选中后靠 Delete 删除。
        if self._tools_enabled and self._document.find_pin(hit) is not None:
            self._dragging_id = hit
            self._drag_start = QPointF(screen)
            self._drag_moved = False
            pin = self._document.find_pin(hit)
            self._drag_origin = self._screen_of(pin) if pin is not None else None
        self._repaint()

    def handle_double_click(self, screen: QPointF) -> bool:
        """双击：结束画线或量距（末点已由 press 加入，此处只提交）。"""
        if self._mode in {InteractionMode.DRAW_LINE, InteractionMode.DRAW_CURVE} and self._draft_vertices:
            self._commit_draft_line()
            return True
        if self._mode is InteractionMode.MEASURE and self._measure_vertices:
            self._finish_measure()
            return True
        if self._tools_enabled and self._mode is InteractionMode.VIEW:
            hit = self.hit_test(screen)
            if hit and self._document.find_pin(hit) is not None:
                self.select(hit)
                self.rename_requested.emit(hit)
                return True
            if hit and self._document.find_line(hit) is not None:
                self.select(hit)
                self.line_edit_requested.emit(hit)
                return True
        return False

    def handle_right_click(self, _screen: QPointF) -> bool:
        """右键：画线结束并落库；量距取消当前草稿。"""
        if self._mode in {InteractionMode.DRAW_LINE, InteractionMode.DRAW_CURVE} and self._draft_vertices:
            self._commit_draft_line()
            return True
        if self._mode is InteractionMode.MEASURE and self._measure_vertices:
            self._measure_vertices.clear()
            self._draft_cursor = None
            self._repaint()
            self.status_message.emit("已取消量距。")
            return True
        return False

    def handle_key(self, key: int) -> bool:
        """
        键盘：Esc 退出模式 / 取消草稿，Backspace 撤点，Enter 结束，Delete 删选中。

        返回 ``True`` 表示已处理。
        """
        if key == Qt.Key.Key_Escape:
            return self._on_escape()
        if key == Qt.Key.Key_Backspace:
            return self._on_backspace()
        if key in {Qt.Key.Key_Return, Qt.Key.Key_Enter}:
            return self._on_enter()
        if key == Qt.Key.Key_Delete:
            return self.remove_selected()
        return False

    def _on_escape(self) -> bool:
        """Esc：有草稿先清；否则退出当前工具模式。"""
        if self._mode in {InteractionMode.DRAW_LINE, InteractionMode.DRAW_CURVE} and self._draft_vertices:
            self._draft_vertices.clear()
            self._draft_cursor = None
            self._repaint()
            self.status_message.emit("已取消画线草稿。")
            return True
        if self._mode is InteractionMode.MEASURE and self._measure_vertices:
            self._measure_vertices.clear()
            self._draft_cursor = None
            self._repaint()
            self.status_message.emit("已取消量距。")
            return True
        if self._mode is InteractionMode.SELECT and (
            self._select_start is not None or self._resize_handle or self._committed_corners
        ):
            self._select_start = None
            self._select_current = None
            self._resize_handle = ""
            self._resize_rect = None
            self._committed_corners = None
            self._repaint()
            self.status_message.emit("已取消框选。")
            return True
        if self._mode is not InteractionMode.VIEW:
            self.set_mode(InteractionMode.VIEW)
            self.status_message.emit("已退出当前工具。")
            return True
        if self._selected_id:
            self._selected_id = ""
            self.selection_changed.emit("")
            self._repaint()
            return True
        return False

    def _on_backspace(self) -> bool:
        """Backspace：撤掉量距 / 画线的最后一个顶点。"""
        if self._mode in {InteractionMode.DRAW_LINE, InteractionMode.DRAW_CURVE} and self._draft_vertices:
            self._draft_vertices.pop()
            if not self._draft_vertices:
                self._draft_cursor = None
                self.status_message.emit("画线：点击起点。")
            else:
                meters = path_length_m(self._draft_vertices)
                self.status_message.emit(f"已撤点，当前 {format_distance_m(meters)}")
            self._repaint()
            return True
        if self._mode is InteractionMode.MEASURE and self._measure_vertices:
            self._measure_vertices.pop()
            if not self._measure_vertices:
                self._draft_cursor = None
                self.status_message.emit("量距：点击起点。")
            else:
                meters = path_length_m(self._measure_vertices)
                self.status_message.emit(f"已撤点，当前 {format_distance_m(meters)}")
            self._repaint()
            return True
        if self._selected_id:
            return self.remove_selected()
        return False

    def _on_enter(self) -> bool:
        """Enter：结束画线或量距。"""
        if self._mode in {InteractionMode.DRAW_LINE, InteractionMode.DRAW_CURVE} and self._draft_vertices:
            self._commit_draft_line()
            return True
        if self._mode is InteractionMode.MEASURE and self._measure_vertices:
            self._finish_measure()
            return True
        return False

    def _press_measure(self, screen: QPointF) -> bool:
        lonlat = self._lonlat_at(screen)
        if lonlat is None:
            return True
        if self._measure_vertices and _near_lonlat(self._measure_vertices[-1], lonlat):
            return True
        self._measure_vertices.append(lonlat)
        self._draft_cursor = QPointF(screen)
        if len(self._measure_vertices) == 1:
            self.status_message.emit("量距：继续点击加点，双击/Enter 结束。")
        else:
            meters = path_length_m(self._measure_vertices)
            self.status_message.emit(f"量距中… {format_distance_m(meters)}（大地线）")
        self._repaint()
        return True

    def _finish_measure(self) -> None:
        """结束量距：保留结果文字，清空草稿以便下一段。"""
        vertices = list(self._measure_vertices)
        self._measure_vertices.clear()
        self._draft_cursor = None
        if len(vertices) < 2:
            self.status_message.emit("量距至少需要两个点。")
            self._repaint()
            return
        meters = path_length_m(vertices)
        self.status_message.emit(
            f"合计 {format_distance_m(meters)}（{len(vertices) - 1} 段，大地线）；可继续量下一段。"
        )
        self._repaint()

    def _press_draw_line(self, screen: QPointF) -> bool:
        lonlat = self._lonlat_at(screen)
        if lonlat is None:
            return True
        if self._draft_vertices and _near_lonlat(self._draft_vertices[-1], lonlat):
            return True
        self._draft_vertices.append(lonlat)
        self._draft_cursor = QPointF(screen)
        if len(self._draft_vertices) == 1:
            self.status_message.emit("画线：继续点击加点，双击/Enter/右键结束。")
        else:
            meters = path_length_m(self._draft_vertices)
            self.status_message.emit(f"画线中… 当前 {format_distance_m(meters)}")
        self._repaint()
        return True

    def _commit_draft_line(self) -> None:
        """把草稿折线写入文档。"""
        vertices = tuple(self._draft_vertices)
        self._draft_vertices.clear()
        self._draft_cursor = None
        if len(vertices) < 2:
            self.status_message.emit("折线至少需要两个点。")
            self._repaint()
            return
        curve = self._draft_curve or self._mode is InteractionMode.DRAW_CURVE
        drawn = smooth_curve(vertices) if curve else vertices
        line = LineAnnotation(
            id=new_annotation_id(),
            vertices=drawn,
            label=format_distance_m(path_length_m(drawn)),
            show_length=True,
            curve=curve,
        )
        self._document.replace_line(line)
        self._selected_id = line.id
        self.selection_changed.emit(line.id)
        self.changed.emit()
        self.set_mode(InteractionMode.VIEW)
        self.status_message.emit(f"已添加折线 {line.label}")

    def handle_move(self, screen: QPointF) -> bool:
        """
        鼠标移动。返回 ``True`` 表示已处理，画布不要再平移。

        拖动图钉时把它移到光标处；框选时更新选框；画线/量距时更新橡皮筋。
        """
        if self._resize_handle and self._resize_rect is not None:
            self._resize_rect = _resized_rect(self._resize_rect, self._resize_handle, screen)
            self._repaint()
            return True

        if self._select_start is not None:
            self._select_current = QPointF(screen)
            self._repaint()
            return True

        if self._mode is InteractionMode.SELECT:
            self._update_select_cursor(screen)

        if self._mode in {InteractionMode.DRAW_LINE, InteractionMode.DRAW_CURVE} and self._draft_vertices:
            self._draft_cursor = QPointF(screen)
            self._repaint()
            return True

        if self._mode is InteractionMode.MEASURE and self._measure_vertices:
            self._draft_cursor = QPointF(screen)
            self._repaint()
            return True

        if not self._dragging_id:
            return False
        delta = screen - self._drag_start
        if not self._drag_moved and abs(delta.x()) + abs(delta.y()) < _DRAG_THRESHOLD_PX:
            return True
        self._drag_moved = True
        world = self._canvas.screen_to_world(screen.x(), screen.y())
        lon, lat = self._unproject(*world)
        pin = self._document.find_pin(self._dragging_id)
        if pin is not None:
            self._document.replace_pin(pin.moved_to(lon, lat))
            self._repaint()
        return True

    def handle_release(self, screen: QPointF) -> bool:
        """
        左键松开。返回 ``True`` 表示已处理。

        拖动过图钉才发 ``changed``——只是点一下选中，不该把文件标记成已修改。
        """
        if self._resize_handle:
            rect = self._resize_rect
            self._resize_handle = ""
            self._resize_rect = None
            self._repaint()
            if rect is not None and rect.width() > _MIN_SELECTION_PX and rect.height() > _MIN_SELECTION_PX:
                self._emit_selection(rect)
            return True

        if self._select_start is not None:
            start = self._select_start
            self._select_start = None
            self._select_current = None
            rect = _normalized_rect(start, screen)
            self._repaint()
            if rect.width() > 8 and rect.height() > 8:
                self._emit_selection(rect)
            return True

        if not self._dragging_id:
            return False
        moved = self._drag_moved
        self._dragging_id = ""
        self._drag_moved = False
        self._drag_origin = None
        if moved:
            self.changed.emit()
        return True

    def _world_bounds(self, screen_rect: QRectF) -> tuple[float, float, float, float]:
        """屏幕矩形 → 世界坐标包围盒。"""
        corners = (
            self._canvas.screen_to_world(screen_rect.left(), screen_rect.top()),
            self._canvas.screen_to_world(screen_rect.right(), screen_rect.top()),
            self._canvas.screen_to_world(screen_rect.right(), screen_rect.bottom()),
            self._canvas.screen_to_world(screen_rect.left(), screen_rect.bottom()),
        )
        xs = [point[0] for point in corners]
        ys = [point[1] for point in corners]
        return (min(xs), min(ys), max(xs), max(ys))

    def _world_corners(self, screen_rect: QRectF) -> tuple[tuple[float, float], ...]:
        """屏幕矩形四角的世界坐标，顺序为左上、右上、右下、左下。"""
        return (
            self._canvas.screen_to_world(screen_rect.left(), screen_rect.top()),
            self._canvas.screen_to_world(screen_rect.right(), screen_rect.top()),
            self._canvas.screen_to_world(screen_rect.right(), screen_rect.bottom()),
            self._canvas.screen_to_world(screen_rect.left(), screen_rect.bottom()),
        )

    # ------------------------------------------------------------- 绘制

    def paint(self, painter: QPainter, *, scale_hint: float = 1.0) -> None:
        """
        把图钉、折线与草稿画到画布上。

        符号图例与指北针故意不画：它们属于排版元素，只在框选导出 / 预览成品中出现。
        """
        draft = self._draft_vertices or self._measure_vertices
        if self._document.lines or draft:
            paint_lines(
                painter,
                self._document.lines,
                lambda lon, lat: self._projected_screen(lon, lat),
                scale_hint=scale_hint,
                draft_vertices=draft or None,
                draft_cursor=self._draft_cursor if draft else None,
                draft_curve=self._draft_curve,
                show_lengths=self._show_lengths,
            )
            selected = self._document.find_line(self._selected_id)
            if selected is not None:
                self._paint_selected_line(painter, selected, scale_hint)
        if self._document.pins:
            paint_pins(
                painter,
                self._document.pins,
                self._symbol,
                lambda lon, lat: self._projected_screen(lon, lat),
                scale_hint=scale_hint,
                selected_id=self._selected_id,
                name_visibility=self._name_visibility,
            )
        self._paint_measure_label(painter, scale_hint)

    def _paint_measure_label(self, painter: QPainter, scale_hint: float) -> None:
        """量距进行中时，在折线中点旁标出当前合计距离。"""
        if self._mode is not InteractionMode.MEASURE or len(self._measure_vertices) < 2:
            return
        pts = [self._projected_screen(lon, lat) for lon, lat in self._measure_vertices]
        pts = [p for p in pts if p is not None]
        if len(pts) < 2:
            return
        mid = pts[len(pts) // 2]
        text = format_distance_m(path_length_m(self._measure_vertices))
        font = QFont(painter.font())
        font.setPixelSize(max(9, int(11 * scale_hint)))
        painter.save()
        painter.setFont(font)
        metrics = QFontMetrics(font)
        width = metrics.horizontalAdvance(text) + 8
        height = metrics.height() + 4
        rect = QRectF(mid.x() - width / 2, mid.y() - height - 6, width, height)
        painter.setPen(QPen(QColor(160, 160, 160), 1.0))
        painter.setBrush(QColor(255, 255, 255, 230))
        painter.drawRoundedRect(rect, 3, 3)
        painter.setPen(QColor("#F57F17"))
        painter.drawText(rect, int(Qt.AlignmentFlag.AlignCenter), text)
        painter.restore()

    def _projected_screen(self, lon: float, lat: float) -> QPointF | None:
        """经纬度 → 屏幕坐标。"""
        try:
            x, y = self._project(lon, lat)
        except Exception:  # noqa: BLE001
            return None
        return self._canvas.world_to_screen(x, y)

    def _paint_selected_line(self, painter: QPainter, line: LineAnnotation, scale_hint: float) -> None:
        """给当前选中的折线加一圈虚线，方便看出正在改哪一条。"""
        pts = [self._projected_screen(lon, lat) for lon, lat in line.vertices]
        pts = [p for p in pts if p is not None]
        if len(pts) < 2:
            return
        painter.save()
        pen = QPen(QColor("#1565C0"), max(1.4, line.width_px * scale_hint + 2.0), Qt.PenStyle.DashLine)
        pen.setCapStyle(Qt.PenCapStyle.RoundCap)
        painter.setPen(pen)
        for index in range(1, len(pts)):
            painter.drawLine(pts[index - 1], pts[index])
        painter.restore()

    def restore_last_selection(self) -> bool:
        """把上次框选的范围重新摆回屏幕，供拖边调整。"""
        if self._last_selection is None or len(self._last_selection.corners) < 4:
            return False
        self._committed_corners = tuple(self._last_selection.corners[:4])
        self._repaint()
        return True

    def restore_selection(
        self,
        bounds: tuple[float, float, float, float] | None,
        corners: tuple[tuple[float, float], ...] | None,
    ) -> bool:
        """按出图会话里记下的范围恢复选框。"""
        if corners and len(corners) >= 4:
            world_corners = tuple((float(x), float(y)) for x, y in corners[:4])
            if bounds is None:
                xs = [point[0] for point in world_corners]
                ys = [point[1] for point in world_corners]
                bounds = (min(xs), min(ys), max(xs), max(ys))
            self._last_selection = SelectionRect(bounds, world_corners)
            return self.restore_last_selection()
        return self.restore_last_selection()

    def committed_screen_rect(self) -> QRectF | None:
        """当前可拖边的选框，屏幕坐标。没有已确认选框时返回 ``None``。"""
        if self._resize_rect is not None:
            return QRectF(self._resize_rect)
        if not self._committed_corners:
            return None
        points = [self._canvas.world_to_screen(x, y) for x, y in self._committed_corners]
        xs = [point.x() for point in points]
        ys = [point.y() for point in points]
        return QRectF(min(xs), min(ys), max(xs) - min(xs), max(ys) - min(ys))

    def paint_selection_overlay(self, painter: QPainter) -> None:
        """画未完成的框选矩形。用虚线 + 半透明填充，和选中图钉的样式区分开。"""
        rect: QRectF | None = None
        if self._select_start is not None and self._select_current is not None:
            rect = _normalized_rect(self._select_start, self._select_current)
        elif self._mode is InteractionMode.SELECT:
            rect = self.committed_screen_rect()
        if rect is None:
            return
        painter.save()
        painter.setPen(QPen(QColor("#1565C0"), 1.6, Qt.PenStyle.DashLine))
        painter.setBrush(QColor(21, 101, 192, 36))
        painter.drawRect(rect)
        if self._select_start is None:
            self._paint_resize_handles(painter, rect)
        painter.restore()

    def _emit_selection(self, rect: QRectF) -> None:
        """把屏幕选框收成世界范围，并记下来供下次拖边。"""
        selection = SelectionRect(self._world_bounds(rect), self._world_corners(rect))
        self._last_selection = selection
        self._committed_corners = selection.corners
        self.region_selected.emit(selection)

    def _hit_resize_handle(self, screen: QPointF) -> str:
        """光标落在哪条边或哪个角上。没命中返回空串。"""
        rect = self.committed_screen_rect()
        if rect is None:
            return ""
        return _resize_handle_at(rect, screen)

    def _update_select_cursor(self, screen: QPointF) -> None:
        """框选模式下，靠近边角时换成拖动光标。"""
        handle = self._hit_resize_handle(screen)
        cursor = _cursor_for_handle(handle)
        setter = getattr(self._canvas, "setCursor", None)
        if callable(setter):
            setter(cursor)

    def _paint_resize_handles(self, painter: QPainter, rect: QRectF) -> None:
        """在选框四角和四边中点画出可拖的小方块。"""
        painter.setPen(QPen(QColor("#1565C0"), 1.0))
        painter.setBrush(QColor("#FFFFFF"))
        size = 6.0
        for point in _handle_points(rect):
            painter.drawRect(QRectF(point.x() - size / 2, point.y() - size / 2, size, size))


def _normalized_rect(a: QPointF, b: QPointF) -> QRectF:
    """两点构成的矩形，自动摆正方向。"""
    left = min(a.x(), b.x())
    top = min(a.y(), b.y())
    return QRectF(left, top, abs(b.x() - a.x()), abs(b.y() - a.y()))


def _handle_points(rect: QRectF) -> tuple[QPointF, ...]:
    """选框四角和四边中点。"""
    left, top, right, bottom = rect.left(), rect.top(), rect.right(), rect.bottom()
    mid_x = rect.center().x()
    mid_y = rect.center().y()
    return (
        QPointF(left, top),
        QPointF(mid_x, top),
        QPointF(right, top),
        QPointF(right, mid_y),
        QPointF(right, bottom),
        QPointF(mid_x, bottom),
        QPointF(left, bottom),
        QPointF(left, mid_y),
    )


def _resize_handle_at(rect: QRectF, screen: QPointF) -> str:
    """判断光标靠近哪条边或哪个角。角优先于边。"""
    x, y = screen.x(), screen.y()
    near_left = abs(x - rect.left()) <= _RESIZE_HANDLE_PX
    near_right = abs(x - rect.right()) <= _RESIZE_HANDLE_PX
    near_top = abs(y - rect.top()) <= _RESIZE_HANDLE_PX
    near_bottom = abs(y - rect.bottom()) <= _RESIZE_HANDLE_PX
    inside_x = rect.left() - _RESIZE_HANDLE_PX <= x <= rect.right() + _RESIZE_HANDLE_PX
    inside_y = rect.top() - _RESIZE_HANDLE_PX <= y <= rect.bottom() + _RESIZE_HANDLE_PX
    if not (inside_x and inside_y):
        return ""
    vertical = "n" if near_top else "s" if near_bottom else ""
    horizontal = "w" if near_left else "e" if near_right else ""
    return f"{vertical}{horizontal}"


def _resized_rect(rect: QRectF, handle: str, screen: QPointF) -> QRectF:
    """按拖到的边或角改选框，并保持最小边长。"""
    left, top, right, bottom = rect.left(), rect.top(), rect.right(), rect.bottom()
    if "w" in handle:
        left = min(screen.x(), right - _MIN_SELECTION_PX)
    if "e" in handle:
        right = max(screen.x(), left + _MIN_SELECTION_PX)
    if "n" in handle:
        top = min(screen.y(), bottom - _MIN_SELECTION_PX)
    if "s" in handle:
        bottom = max(screen.y(), top + _MIN_SELECTION_PX)
    return _normalized_rect(QPointF(left, top), QPointF(right, bottom))


def _cursor_for_handle(handle: str) -> Qt.CursorShape:
    """边角对应的系统拖动光标。"""
    mapping = {
        "n": Qt.CursorShape.SizeVerCursor,
        "s": Qt.CursorShape.SizeVerCursor,
        "e": Qt.CursorShape.SizeHorCursor,
        "w": Qt.CursorShape.SizeHorCursor,
        "nw": Qt.CursorShape.SizeFDiagCursor,
        "se": Qt.CursorShape.SizeFDiagCursor,
        "ne": Qt.CursorShape.SizeBDiagCursor,
        "sw": Qt.CursorShape.SizeBDiagCursor,
    }
    return mapping.get(handle, Qt.CursorShape.CrossCursor)


def _point_seg_dist2(point: QPointF, a: QPointF, b: QPointF) -> float:
    """点到线段的距离平方（屏幕像素）。"""
    dx = b.x() - a.x()
    dy = b.y() - a.y()
    length2 = dx * dx + dy * dy
    if length2 <= 1e-9:
        ex = point.x() - a.x()
        ey = point.y() - a.y()
        return ex * ex + ey * ey
    t = ((point.x() - a.x()) * dx + (point.y() - a.y()) * dy) / length2
    t = max(0.0, min(1.0, t))
    px = a.x() + t * dx
    py = a.y() + t * dy
    ex = point.x() - px
    ey = point.y() - py
    return ex * ex + ey * ey


def _near_lonlat(a: tuple[float, float], b: tuple[float, float]) -> bool:
    """两点经纬度是否近到可视作同一顶点。"""
    return abs(a[0] - b[0]) < _VERTEX_DEDUP_DEG and abs(a[1] - b[1]) < _VERTEX_DEDUP_DEG
