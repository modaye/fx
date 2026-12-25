"""出图预览的缩放按钮与说明行距。

对应用户反馈：
1. 出图预览只有滚轮能缩放，希望有放大、缩小按钮；
2. 说明框正文行与行之间空隙偏大，要压紧一点。
"""

from __future__ import annotations

from PySide6.QtGui import QFont, QFontMetrics, QImage

from fx.features.map.infrastructure.map_export.renderer import _note_layout, note_line_height
from fx.features.map.presentation.widgets.sheet_preview_canvas import ExportPreviewCanvas


def _canvas(qapp) -> ExportPreviewCanvas:  # noqa: ARG001
    canvas = ExportPreviewCanvas()
    canvas.resize(800, 600)
    image = QImage(800, 600, QImage.Format.Format_ARGB32)
    image.fill(0xFFFFFFFF)
    canvas.set_sheet(image, "", None)
    canvas.show()
    qapp.processEvents()
    canvas._fit()
    return canvas


def test_zoom_buttons_change_scale(qapp) -> None:
    """放大、缩小按钮改变预览比例，适合窗口回到整图。"""
    canvas = _canvas(qapp)
    try:
        fit_scale = canvas._scale
        canvas.zoom_by(1.25)
        assert canvas._scale > fit_scale
        zoomed = canvas._scale
        canvas.zoom_by(1 / 1.25)
        assert abs(canvas._scale - fit_scale) < 1e-6
        assert zoomed > fit_scale
        canvas.fit_to_window()
        assert abs(canvas._scale - canvas._fit_scale()) < 1e-6
    finally:
        canvas.close()


def test_zoom_keeps_image_visible(qapp) -> None:
    """缩放后图仍在视口内，不会因为放大就跑到窗口外。"""
    canvas = _canvas(qapp)
    try:
        canvas.zoom_by(1.25)
        canvas.zoom_by(1.25)
        origin = canvas._origin
        width = canvas._image.width() * canvas._scale
        height = canvas._image.height() * canvas._scale
        assert origin.x() < canvas.width()
        assert origin.y() < canvas.height()
        assert origin.x() + width > 0
        assert origin.y() + height > 0
    finally:
        canvas.close()


def test_fit_after_zoom_restores_follow_resize(qapp) -> None:
    """点过适合窗口后，窗口尺寸变化会重新贴合，不会停在放大状态。"""
    canvas = _canvas(qapp)
    try:
        canvas.zoom_by(1.25)
        canvas.fit_to_window()
        assert canvas._user_adjusted is False
        canvas.resize(1000, 700)
        qapp.processEvents()
        assert abs(canvas._scale - canvas._fit_scale()) < 1e-6
    finally:
        canvas.close()


def test_note_line_height_is_tighter_than_font_height() -> None:
    """说明正文行距比字体默认行高更紧，段前段后不再空太多。"""
    font = QFont("Microsoft YaHei")
    font.setPixelSize(14)
    metrics = QFontMetrics(font)
    assert note_line_height(metrics) <= metrics.height()
    assert note_line_height(metrics) >= metrics.ascent() + metrics.descent()


def test_note_block_shrinks_after_tightening() -> None:
    """同样的正文，压紧行距后说明块整体变矮。"""
    body = "\n".join(f"第{index}行说明文字" for index in range(1, 7))
    _hf, _bf, lines, heading_height, _w, box_height = _note_layout(
        "工程简要说明",
        body,
        "Microsoft YaHei",
        960,
        heading_px=18,
        body_px=14,
        sheet_height=720,
    )
    font = QFont("Microsoft YaHei")
    font.setPixelSize(14)
    metrics = QFontMetrics(font)
    assert len(lines) >= 2
    assert box_height < heading_height + len(lines) * metrics.height() + 1
