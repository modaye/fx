"""跨越封网拾取：点下去没反应时必须有提示，不能静默丢弃。

对应用户反馈：点了几次拾取不成功，按钮始终不打勾、也不出坐标，
看不出是没点上还是被当成别的操作吃掉了。
"""

from __future__ import annotations

import pytest
from PySide6.QtCore import QPoint, Qt
from PySide6.QtGui import QMouseEvent
from PySide6.QtWidgets import QApplication, QMessageBox

from fx.features.crossing_net.domain.crossing_net import CrossingPointField, CrossingPointKind, XY
from fx.features.crossing_net.presentation.pick_dialog import (
    CrossingNetPointPicker,
    _CanvasPointFilter,
)


def _field() -> CrossingPointField:
    return CrossingPointField(
        kind=CrossingPointKind.LEFT_TOWER,
        label="测试点",
        header_x="X",
        header_y="Y",
        group="left",
    )


def _canvas(qapp: QApplication):  # noqa: ANN202
    from cad_editor import CadCanvas

    canvas = CadCanvas(with_palette=False)
    canvas.resize(800, 600)
    canvas.show()
    canvas.new_document()
    qapp.processEvents()
    return canvas


def _press(target, pos: QPoint, modifiers=Qt.KeyboardModifier.NoModifier) -> QMouseEvent:
    return QMouseEvent(
        QMouseEvent.Type.MouseButtonPress,
        pos,
        target.mapToGlobal(pos),
        Qt.MouseButton.LeftButton,
        Qt.MouseButton.LeftButton,
        modifiers,
    )


def test_shift_click_reports_hint_instead_of_silence(qapp: QApplication, monkeypatch) -> None:
    """宿主拾取时按 Shift 点击被画布当作平移，必须提示，不能什么都不发生。"""
    from fx.features.cad.infrastructure.service import release_cad_canvas

    canvas = _canvas(qapp)
    try:
        hints: list[str] = []
        monkeypatch.setattr(
            QMessageBox,
            "information",
            lambda *args, **kwargs: hints.append(args[2] if len(args) > 2 else ""),
        )
        picker = CrossingNetPointPicker(canvas)
        picker.start()
        target = canvas.viewport
        qapp.sendEvent(target, _press(target, QPoint(400, 300), Qt.KeyboardModifier.ShiftModifier))
        qapp.processEvents()
        assert hints, "Shift+点击应给出提示"
        assert "Shift" in hints[0]
    finally:
        release_cad_canvas(canvas)


def test_plain_click_still_picks(qapp: QApplication) -> None:
    """普通左键点击仍然正常回传坐标，不受提示逻辑影响。"""
    from fx.features.cad.infrastructure.service import release_cad_canvas

    canvas = _canvas(qapp)
    try:
        picked: list[XY] = []
        picker = CrossingNetPointPicker(canvas)
        picker.picked.connect(picked.append)
        picker.start()
        target = canvas.viewport
        qapp.sendEvent(target, _press(target, QPoint(400, 300)))
        qapp.processEvents()
        assert picked, "普通点击应回传坐标"
    finally:
        release_cad_canvas(canvas)


def test_filter_keeps_host_pick_on_plain_click(qapp: QApplication) -> None:
    """普通点击交给视口自己捕捉，事件过滤器不抢事件。"""
    from fx.features.cad.infrastructure.service import release_cad_canvas

    canvas = _canvas(qapp)
    try:
        results: list[XY] = []
        filt = _CanvasPointFilter(canvas, results.append)
        filt.install()
        target = canvas.viewport
        event = _press(target, QPoint(400, 300))
        consumed = filt.eventFilter(target, event)
        qapp.processEvents()
        assert consumed is False, "宿主拾取时事件应留给视口"
        filt.uninstall()
    finally:
        release_cad_canvas(canvas)


def test_esc_still_cancels(qapp: QApplication) -> None:
    """Esc 仍然取消拾取。"""
    from fx.features.cad.infrastructure.service import release_cad_canvas

    canvas = _canvas(qapp)
    try:
        cancelled: list[bool] = []
        picker = CrossingNetPointPicker(canvas)
        picker.cancelled.connect(lambda: cancelled.append(True))
        picker.start()
        target = canvas.viewport
        from PySide6.QtGui import QKeyEvent

        qapp.sendEvent(
            target,
            QKeyEvent(
                QKeyEvent.Type.KeyPress,
                Qt.Key.Key_Escape,
                Qt.KeyboardModifier.NoModifier,
            ),
        )
        qapp.processEvents()
        assert cancelled == [True]
    finally:
        release_cad_canvas(canvas)
