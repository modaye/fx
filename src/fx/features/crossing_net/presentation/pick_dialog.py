"""从图上拾取跨越封网点位坐标。"""

from __future__ import annotations

import contextlib
from typing import Callable

from PySide6.QtCore import QEvent, QObject, Qt, Signal
from PySide6.QtGui import QMouseEvent
from PySide6.QtWidgets import (
    QDialog,
    QDialogButtonBox,
    QDoubleSpinBox,
    QFormLayout,
    QHBoxLayout,
    QLabel,
    QMessageBox,
    QPushButton,
    QVBoxLayout,
    QWidget,
)

from fx.features.crossing_net.domain.crossing_net import CrossingPointField, XY


def _resolve_canvas_viewport(canvas: QWidget) -> QWidget:
    """解析实际可点选的视口。

    ``CadCanvas.viewport`` 是属性（返回 ``CommandViewport``），
    ``QGraphicsView.viewport`` 才是方法。二者都要兼容。
    """
    viewport = getattr(canvas, "viewport", None)
    if viewport is None:
        return canvas
    if callable(viewport) and not isinstance(viewport, QWidget):
        return viewport()
    if isinstance(viewport, QWidget):
        return viewport
    return canvas


class CrossingNetPointPicker(QObject):
    """无模态框的图上点选：点按钮后直接在画布捕捉一点。"""

    picked = Signal(object)
    cancelled = Signal()

    def __init__(self, canvas: QWidget, parent: QObject | None = None) -> None:
        super().__init__(parent)
        self._canvas = canvas
        self._filter: _CanvasPointFilter | None = None

    def start(self) -> None:
        """开始一次点选。"""
        self.stop()
        self._filter = _CanvasPointFilter(
            self._canvas,
            self._on_picked,
            on_cancel=self._on_cancelled,
        )
        self._filter.install()

    def stop(self) -> None:
        """结束点选并卸下事件过滤。"""
        if self._filter is not None:
            self._filter.uninstall()
            self._filter = None

    def _on_picked(self, point: XY) -> None:
        self.stop()
        self.picked.emit(point)

    def _on_cancelled(self) -> None:
        self.stop()
        self.cancelled.emit()


class CrossingNetPickDialog(QDialog):
    """显示 X/Y，支持「拾取」在 CAD 画布上点选一点后回填。"""

    def __init__(
        self,
        field: CrossingPointField,
        *,
        initial: XY | None = None,
        canvas: QWidget | None = None,
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self.setWindowTitle(f"{field.label}坐标拾取")
        self._field = field
        self._canvas = canvas
        self._pick_filter: _CanvasPointFilter | None = None

        root = QVBoxLayout(self)
        root.addWidget(
            QLabel(f"为「{field.label}」指定图面坐标。可手工输入，或点「拾取」在图上选择。")
        )

        form = QFormLayout()
        self._x = QDoubleSpinBox()
        self._y = QDoubleSpinBox()
        for spin in (self._x, self._y):
            spin.setDecimals(6)
            spin.setRange(-1e9, 1e9)
            spin.setSingleStep(0.1)
        if initial is not None:
            self._x.setValue(initial.x)
            self._y.setValue(initial.y)
        form.addRow("X 坐标", self._x)
        form.addRow("Y 坐标", self._y)
        root.addLayout(form)

        pick_btn = QPushButton("拾取…")
        pick_btn.clicked.connect(self._start_pick)
        if canvas is None:
            pick_btn.setEnabled(False)
            pick_btn.setToolTip("画布未就绪，无法拾取")
        root.addWidget(pick_btn)

        buttons = QDialogButtonBox(
            QDialogButtonBox.StandardButton.Save | QDialogButtonBox.StandardButton.Cancel
        )
        buttons.button(QDialogButtonBox.StandardButton.Save).setText("保存")
        buttons.accepted.connect(self.accept)
        buttons.rejected.connect(self.reject)
        row = QHBoxLayout()
        row.addStretch()
        row.addWidget(buttons)
        root.addLayout(row)

    def result_point(self) -> XY:
        """对话框接受后的坐标。"""
        return XY(float(self._x.value()), float(self._y.value()))

    def _start_pick(self) -> None:
        """进入图上点选。

        对话框在 ``exec()`` 下是模态的，会禁用父窗口；必须先 ``hide()``，
        否则用户根本点不到画布。
        """
        if self._canvas is None:
            return
        self._stop_pick()
        self.hide()
        self._pick_filter = _CanvasPointFilter(
            self._canvas,
            self._on_picked,
            on_cancel=self._on_pick_cancelled,
        )
        self._pick_filter.install()

    def _on_picked(self, point: XY) -> None:
        self._x.setValue(point.x)
        self._y.setValue(point.y)
        self._stop_pick()
        self.setWindowTitle(f"{self._field.label}坐标拾取")
        self._restore_dialog()
        self.setToolTip(f"已拾取 ({point.x:.3f}, {point.y:.3f})")

    def _on_pick_cancelled(self) -> None:
        self._stop_pick()
        self.setWindowTitle(f"{self._field.label}坐标拾取")
        self._restore_dialog()
        self.setToolTip("已取消图上拾取")

    def _restore_dialog(self) -> None:
        """拾取结束：重新显示模态对话框。"""
        self.show()
        self.raise_()
        self.activateWindow()

    def _stop_pick(self) -> None:
        if self._pick_filter is not None:
            self._pick_filter.uninstall()
            self._pick_filter = None

    def reject(self) -> None:
        self._stop_pick()
        super().reject()

    def accept(self) -> None:
        self._stop_pick()
        super().accept()

    def closeEvent(self, event) -> None:  # noqa: N802
        self._stop_pick()
        super().closeEvent(event)


class _CanvasPointFilter(QObject):
    """在画布视口上拦截一次左键，换算为世界坐标。"""

    def __init__(
        self,
        canvas: QWidget,
        on_point: Callable[[XY], None],
        *,
        on_cancel: Callable[[], None] | None = None,
    ) -> None:
        super().__init__(canvas)
        self._canvas = canvas
        self._on_point = on_point
        self._on_cancel = on_cancel
        self._target: QWidget | None = None
        self._host_pick = False

    def install(self) -> None:
        target = _resolve_canvas_viewport(self._canvas)
        self._target = target
        target.installEventFilter(self)
        target.setCursor(Qt.CursorShape.CrossCursor)
        target.setFocus(Qt.FocusReason.OtherFocusReason)
        begin = getattr(target, "begin_host_pick", None)
        if callable(begin):
            begin()
            self._host_pick = True
            picked = getattr(target, "point_picked", None)
            cancelled = getattr(target, "point_pick_cancelled", None)
            if picked is not None:
                picked.connect(self._on_host_picked)
            if cancelled is not None:
                cancelled.connect(self._on_host_cancelled)

    def uninstall(self) -> None:
        if self._target is not None:
            if self._host_pick:
                picked = getattr(self._target, "point_picked", None)
                cancelled = getattr(self._target, "point_pick_cancelled", None)
                if picked is not None:
                    with contextlib.suppress(TypeError, RuntimeError):
                        picked.disconnect(self._on_host_picked)
                if cancelled is not None:
                    with contextlib.suppress(TypeError, RuntimeError):
                        cancelled.disconnect(self._on_host_cancelled)
                end = getattr(self._target, "end_host_pick", None)
                if callable(end):
                    end()
                self._host_pick = False
            self._target.removeEventFilter(self)
            self._target.unsetCursor()
            self._target = None

    def _on_host_picked(self, x: float, y: float, _kind: str) -> None:
        self._on_point(XY(float(x), float(y)))

    def _on_host_cancelled(self) -> None:
        if self._on_cancel is not None:
            self._on_cancel()

    def eventFilter(self, watched: QObject, event: QEvent) -> bool:  # noqa: N802
        if watched is not self._target:
            return False
        if event.type() == QEvent.Type.KeyPress and event.key() == Qt.Key.Key_Escape:  # type: ignore[attr-defined]
            self.uninstall()
            if self._on_cancel is not None:
                self._on_cancel()
            return True
        if event.type() != QEvent.Type.MouseButtonPress:
            return False
        mouse = event  # type: ignore[assignment]
        if not isinstance(mouse, QMouseEvent):
            return False
        if mouse.button() != Qt.MouseButton.LeftButton:
            return False

        # 点到浮动工具条 / 草图条时不要当成图面拾取
        child = self._target.childAt(mouse.position().toPoint())
        if child is not None and self._is_chrome_overlay(child):
            return False

        # 新画布自己做捕捉并回传坐标，这里只把点击留给视口。
        if self._host_pick:
            # 画布把 Shift+左键留给平移，这种点击不会回传坐标。
            # 不提示的话，用户会以为拾取按钮坏了。
            if bool(mouse.modifiers() & Qt.KeyboardModifier.ShiftModifier):
                QMessageBox.information(
                    self._canvas,
                    "拾取提示",
                    "按住 Shift 点击会平移图纸，不会拾取坐标。请直接单击图面。",
                )
            return False

        point = self._world_from_screen(mouse.position().x(), mouse.position().y())
        if point is None:
            QMessageBox.warning(self._canvas, "拾取失败", "无法换算世界坐标。")
            return True
        self._on_point(point)
        return True

    @staticmethod
    def _is_chrome_overlay(widget: QWidget) -> bool:
        """是否点在画布浮动饰件上（工具条、草图条、命令面板等）。"""
        chrome_names = {"tool_rail", "draft_bar", "command_palette", "edit_strip"}
        current: QWidget | None = widget
        while current is not None:
            name = current.objectName()
            if name in chrome_names:
                return True
            # 类名兜底（未设 objectName 时）
            cls = type(current).__name__
            if cls in {"ToolRail", "DraftBar", "CommandPalette", "EditStrip"}:
                return True
            current = current.parentWidget()
        return False

    def _world_from_screen(self, sx: float, sy: float) -> XY | None:
        widget = _resolve_canvas_viewport(self._canvas)
        view_attr = getattr(widget, "view", None)
        view = view_attr() if callable(view_attr) else getattr(widget, "view", None)
        if view is None:
            view = getattr(widget, "_view", None)
        if view is None:
            return None
        width = max(1, widget.width())
        height = max(1, widget.height())
        wx, wy = view.screen_to_world(sx, sy, width, height)
        return XY(float(wx), float(wy))


__all__ = ["CrossingNetPickDialog", "CrossingNetPointPicker"]
