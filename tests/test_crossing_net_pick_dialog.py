"""跨越封网拾取对话框：视口解析与模态下可点选。"""

from __future__ import annotations

import sys

from PySide6.QtCore import Qt
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication

from fx.features.crossing_net.domain.crossing_net import CrossingPointField, CrossingPointKind, XY
from fx.features.crossing_net.presentation.pick_dialog import (
    CrossingNetPickDialog,
    CrossingNetPointPicker,
    _resolve_canvas_viewport,
)


def test_resolve_viewport_property() -> None:
    """CadCanvas.viewport 是属性，应直接返回视口控件。"""
    from cad_editor import CadCanvas

    from fx.features.cad.infrastructure.service import release_cad_canvas

    canvas = CadCanvas(with_palette=False)
    try:
        vp = _resolve_canvas_viewport(canvas)
        assert vp is canvas.viewport
        assert vp is not canvas
    finally:
        release_cad_canvas(canvas)


def test_pick_hides_dialog_and_hits_viewport(qapp: QApplication) -> None:
    """点「拾取」后对话框隐藏，事件过滤器装在 CommandViewport 上。"""
    from cad_editor import CadCanvas

    canvas = CadCanvas(with_palette=True)
    canvas.resize(800, 600)
    canvas.show()
    canvas.new_document()
    qapp.processEvents()

    field = CrossingPointField(
        kind=CrossingPointKind.LEFT_TOWER,
        label="测试点",
        header_x="X",
        header_y="Y",
        group="left",
    )
    dialog = CrossingNetPickDialog(field, canvas=canvas, initial=XY(1.0, 2.0))
    # 不 exec，直接测 _start_pick
    dialog.show()
    qapp.processEvents()
    assert dialog.isVisible()

    dialog._start_pick()
    qapp.processEvents()
    assert not dialog.isVisible(), "拾取时应隐藏模态框，否则父窗口点不到画布"
    assert dialog._pick_filter is not None
    assert dialog._pick_filter._target is canvas.viewport
    if hasattr(canvas.viewport, "host_pick_active"):
        assert canvas.viewport.host_pick_active

    # Esc 取消应恢复对话框
    QTest.keyClick(canvas.viewport, Qt.Key.Key_Escape)
    qapp.processEvents()
    assert dialog.isVisible()
    assert dialog._pick_filter is None
    dialog.close()
    from fx.features.cad.infrastructure.service import release_cad_canvas

    release_cad_canvas(canvas)


def test_direct_picker_starts_host_snap(qapp: QApplication) -> None:
    """直写拾取应打开画布捕捉会话。"""
    from cad_editor import CadCanvas

    canvas = CadCanvas(with_palette=False)
    canvas.resize(640, 480)
    canvas.show()
    canvas.new_document()
    qapp.processEvents()

    picker = CrossingNetPointPicker(canvas)
    picker.start()
    qapp.processEvents()
    assert picker._filter is not None
    if hasattr(canvas.viewport, "host_pick_active"):
        assert canvas.viewport.host_pick_active
    picker.stop()
    if hasattr(canvas.viewport, "host_pick_active"):
        assert not canvas.viewport.host_pick_active
    from fx.features.cad.infrastructure.service import release_cad_canvas

    release_cad_canvas(canvas)


def main() -> None:
    app = QApplication.instance() or QApplication(sys.argv)
    test_resolve_viewport_property()
    print("  OK resolve viewport")
    test_pick_hides_dialog_and_hits_viewport(app)
    print("  OK pick hide + filter target")
    test_direct_picker_starts_host_snap(app)
    print("  OK direct picker host snap")
    print("全部通过。")


if __name__ == "__main__":
    main()
