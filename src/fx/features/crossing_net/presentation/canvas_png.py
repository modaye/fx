"""CAD 画布与控件截图。仅界面导出示意图时使用。"""

from __future__ import annotations

from loguru import logger

EXPORT_IMAGE_WIDTH = 1920
EXPORT_IMAGE_HEIGHT = 1280

_LOG = "[crossing-net]"


def grab_widget_png(widget: object) -> bytes:
    """把 Qt 控件抓成 PNG 字节（需在 GUI 线程调用）。"""
    from PySide6.QtCore import QByteArray, QBuffer, QIODevice

    grab = getattr(widget, "grab", None)
    if grab is None:
        raise RuntimeError("控件不支持 grab()")
    pixmap = grab()
    if pixmap is None or pixmap.isNull():
        raise RuntimeError("抓取到的位图为空")
    ba = QByteArray()
    buffer = QBuffer(ba)
    buffer.open(QIODevice.OpenModeFlag.WriteOnly)
    if not pixmap.save(buffer, "PNG"):
        raise RuntimeError("PNG 编码失败")
    return bytes(ba.data())


def render_canvas_png(
    canvas: object,
    *,
    width: int = EXPORT_IMAGE_WIDTH,
    height: int = EXPORT_IMAGE_HEIGHT,
    strategy: str = "cluster",
    paper_background: bool = True,
) -> bytes:
    """离屏渲染 CAD 画布为 PNG，不缩放、不刷新当前视口。"""
    from PySide6.QtCore import QByteArray, QBuffer, QIODevice
    from PySide6.QtGui import QColor, QImage

    render = getattr(canvas, "render_to_image", None)
    target = canvas
    if render is None:
        viewport = getattr(canvas, "viewport", None)
        if viewport is not None and not callable(viewport):
            target = viewport
            render = getattr(target, "render_to_image", None)
        elif callable(viewport):
            target = viewport()
            render = getattr(target, "render_to_image", None)

    if render is None:
        logger.warning("{} 画布无离屏渲染，回退为 grab（可能含当前缩放）", _LOG)
        return grab_widget_png(target)

    bg = QColor(255, 255, 255) if paper_background else None
    image = render(width, height, strategy=strategy, background=bg)
    if image is None or not isinstance(image, QImage) or image.isNull():
        raise RuntimeError("离屏渲染得到空图")

    ba = QByteArray()
    buffer = QBuffer(ba)
    buffer.open(QIODevice.OpenModeFlag.WriteOnly)
    if not image.save(buffer, "PNG"):
        raise RuntimeError("PNG 编码失败")
    payload = bytes(ba.data())
    logger.info(
        "{} 离屏渲染 PNG {} bytes {}x{} paper={}",
        _LOG,
        len(payload),
        width,
        height,
        paper_background,
    )
    return payload


__all__ = ["grab_widget_png", "render_canvas_png"]
