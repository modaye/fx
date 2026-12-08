"""画布上的标注交互：落点、选中、拖动、框选。

## 为什么单独成一个类

``OvitalMapCanvas`` 已经有一万行的职责（投影、抽稀、瓦片、命中测试、位图缓存）。
再往里塞拖放、拖动、框选，改一处就得读全文。这里把标注交互收成一个对象，
画布只在相应事件里转发一句，两边都好维护。

## 坐标约定

* 对外一律用**经纬度**（WGS84）。写进 KML 的就是这个。
* 内部判定命中和拖动时用**屏幕像素**，因为"离光标多近"本来就是屏幕概念。

## 两种模式

* ``MODE_VIEW``（默认）：拖动平移地图、滚轮缩放。标注只响应点击选中。
* ``MODE_SELECT``：拖出选框，交出一个世界坐标范围用于导出。

模式切换由工具栏按钮控制。之所以不常驻框选，是因为框选和拖动平移都用左键，
常驻会让"想拖地图结果画了个框"变成高频误操作。
"""

from __future__ import annotations

from dataclasses import dataclass
from enum import Enum

from PySide6.QtCore import QObject, QPointF, QRectF, Qt, Signal
from PySide6.QtGui import QColor, QPainter, QPen

from fx.services.map_annotations.model import (
    AnnotationDocument,
    PinAnnotation,
    SymbolDefinition,
    new_annotation_id,
)
from fx.services.map_annotations.symbols import SymbolLibrary
from fx.ui.widgets.annotation_painter import paint_pins

__all__ = ["AnnotationController", "InteractionMode"]

#: 判定"点中了图钉"的屏幕半径（像素）。比图标略大，容错更好按。
_HIT_RADIUS_PX = 22.0
#: 判定"开始拖动"的最小位移（像素）。太小会把单击误判成拖动。
_DRAG_THRESHOLD_PX = 4.0
#: 名称文字的字号比例（与 annotation_painter 保持一致，用于拖动时重画）。
_DRAG_LABEL_SIZE = 32


class InteractionMode(Enum):
    """画布的交互模式。"""

    VIEW = "view"
    """平移、缩放、选择。默认。"""

    SELECT = "select"
    """拖出矩形选框，用于导出该区域。"""


@dataclass(slots=True)
class SelectionRect:
    """一个框选结果，世界坐标 ``(west, south, east, north)``，单位墨卡托米。"""

    bounds: tuple[float, float, float, float]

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

    region_selected = Signal(object)
    """框选完成，携带 :class:`SelectionRect`。"""

    def __init__(self, canvas, projector, unprojector, parent=None) -> None:
        """
        参数:
            canvas: 承载它的画布。只用 ``update`` / ``width`` / ``height``。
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
        self._dragging_id = ""
        self._drag_start = QPointF()
        self._drag_moved = False
        self._drag_origin: QPointF | None = None
        self._select_start: QPointF | None = None
        self._select_current: QPointF | None = None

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
        return self._select_start is not None

    def set_mode(self, mode: InteractionMode) -> None:
        """切换交互模式。切走时清掉未完成的选框。"""
        if self._mode is mode:
            return
        self._mode = mode
        self._select_start = None
        self._select_current = None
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
        if self._library is None:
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
            # 新落下的图钉默认带上符号名作为标注名，用户嫌吵可以关掉。
            label=symbol.label,
            show_label=True,
        )
        self._document.pins.append(pin)
        self._selected_id = pin.id
        self.selection_changed.emit(pin.id)
        self.changed.emit()
        self._repaint()
        return pin

    def remove_selected(self) -> bool:
        """删除当前选中的标注。删掉了返回 ``True``。"""
        if not self._selected_id:
            return False
        removed = self._document.remove(self._selected_id)
        if removed:
            self._selected_id = ""
            self.selection_changed.emit("")
            self.changed.emit()
            self._repaint()
        return removed

    def rename_selected(self, label: str) -> bool:
        """改当前选中图钉的名称。"""
        pin = self._document.find_pin(self._selected_id)
        if pin is None:
            return False
        from dataclasses import replace

        self._document.replace_pin(replace(pin, label=label))
        self.changed.emit()
        self._repaint()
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
        屏幕上某点命中了哪个图钉。

        从后往前测——后加的图钉画在上层，点选也该优先命中它。
        """
        for pin in reversed(self._document.pins):
            center = self._screen_of(pin)
            if center is None:
                continue
            symbol = self._symbol(pin.symbol_key)
            radius = max(_HIT_RADIUS_PX, symbol.size_px * 0.7)
            if (center.x() - screen.x()) ** 2 + (center.y() - screen.y()) ** 2 <= radius * radius:
                return pin.id
        return ""

    def _screen_of(self, pin: PinAnnotation) -> QPointF | None:
        """图钉中心在屏幕上的位置。"""
        try:
            x, y = self._project(pin.lon, pin.lat)
        except Exception:  # noqa: BLE001 - 坏坐标不该让交互崩掉
            return None
        return self._canvas.world_to_screen(x, y)

    # ------------------------------------------------------------- 事件

    def handle_press(self, screen: QPointF, *, shift: bool = False) -> bool:
        """
        左键按下。返回 ``True`` 表示"已被标注层处理，不要再平移地图"。

        框选模式下始终自己处理；查看模式下只有点中图钉才拦截。
        """
        if self._mode is InteractionMode.SELECT:
            self._select_start = QPointF(screen)
            self._select_current = QPointF(screen)
            return True

        hit = self.hit_test(screen)
        if not hit:
            # 点空白处取消选中，但仍允许拖动地图。
            if self._selected_id:
                self._selected_id = ""
                self.selection_changed.emit("")
                self._repaint()
            return False

        self._selected_id = hit
        self.selection_changed.emit(hit)
        self._dragging_id = hit
        self._drag_start = QPointF(screen)
        self._drag_moved = False
        pin = self._document.find_pin(hit)
        self._drag_origin = self._screen_of(pin) if pin is not None else None
        self._repaint()
        return True

    def handle_move(self, screen: QPointF) -> bool:
        """
        鼠标移动。返回 ``True`` 表示已处理，画布不要再平移。

        拖动图钉时把它移到光标处；框选时更新选框。
        """
        if self._select_start is not None:
            self._select_current = QPointF(screen)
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
        if self._select_start is not None:
            start = self._select_start
            self._select_start = None
            self._select_current = None
            rect = _normalized_rect(start, screen)
            self._repaint()
            if rect.width() > 8 and rect.height() > 8:
                self.region_selected.emit(SelectionRect(self._world_bounds(rect)))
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
        top_left = self._canvas.screen_to_world(screen_rect.left(), screen_rect.top())
        bottom_right = self._canvas.screen_to_world(screen_rect.right(), screen_rect.bottom())
        return (
            min(top_left[0], bottom_right[0]),
            min(top_left[1], bottom_right[1]),
            max(top_left[0], bottom_right[0]),
            max(top_left[1], bottom_right[1]),
        )

    # ------------------------------------------------------------- 绘制

    def paint(self, painter: QPainter, *, scale_hint: float = 1.0) -> None:
        """把所有图钉和未完成的选框画到画布上。"""
        if not self._document.pins:
            return
        paint_pins(
            painter,
            self._document.pins,
            self._symbol,
            lambda lon, lat: self._projected_screen(lon, lat),
            scale_hint=scale_hint,
            selected_id=self._selected_id,
        )

    def _projected_screen(self, lon: float, lat: float) -> QPointF | None:
        """经纬度 → 屏幕坐标。"""
        try:
            x, y = self._project(lon, lat)
        except Exception:  # noqa: BLE001
            return None
        return self._canvas.world_to_screen(x, y)

    def paint_selection_overlay(self, painter: QPainter) -> None:
        """画未完成的框选矩形。用虚线 + 半透明填充，和选中图钉的样式区分开。"""
        if self._select_start is None or self._select_current is None:
            return
        rect = _normalized_rect(self._select_start, self._select_current)
        painter.save()
        painter.setPen(QPen(QColor("#1565C0"), 1.6, Qt.PenStyle.DashLine))
        painter.setBrush(QColor(21, 101, 192, 36))
        painter.drawRect(rect)
        painter.restore()


def _normalized_rect(a: QPointF, b: QPointF) -> QRectF:
    """两点构成的矩形，自动摆正方向。"""
    left = min(a.x(), b.x())
    top = min(a.y(), b.y())
    return QRectF(left, top, abs(b.x() - a.x()), abs(b.y() - a.y()))
