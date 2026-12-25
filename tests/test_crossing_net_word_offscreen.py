"""Word 导出离屏渲染：不改动当前视口。"""

from __future__ import annotations

import sys

from PySide6.QtWidgets import QApplication


def main() -> None:
    app = QApplication.instance() or QApplication(sys.argv)

    from cad_editor import CadCanvas, BG_PAPER
    from cad_editor.view_transform import ViewTransform
    from fx.features.crossing_net.infrastructure.word_export import render_canvas_png

    canvas = CadCanvas(with_palette=False)
    canvas.resize(800, 600)
    canvas.show()
    canvas.new_document()
    app.processEvents()

    # 故意偏一下视口，确认导出不会 zoom_to_extents 把它拉回去
    canvas.viewport.view.center_x = 12.5
    canvas.viewport.view.center_y = -3.0
    canvas.viewport.view.scale = 2.5
    mid = ViewTransform(
        canvas.viewport.view.center_x,
        canvas.viewport.view.center_y,
        canvas.viewport.view.scale,
    )

    png = render_canvas_png(canvas, width=640, height=480, paper_background=True)
    assert png.startswith(b"\x89PNG"), "不是 PNG"
    assert len(png) > 80, "PNG 过小"

    after = canvas.viewport.view
    assert abs(after.center_x - mid.center_x) < 1e-9
    assert abs(after.center_y - mid.center_y) < 1e-9
    assert abs(after.scale - mid.scale) < 1e-9
    assert not canvas.paper_background, "导出白底不应改界面背景"
    _ = BG_PAPER  # 确保可导入

    print("OK offscreen word render preserves view")
    print(f"  png {len(png)} bytes; view scale stayed {after.scale:.6g}")


if __name__ == "__main__":
    main()
