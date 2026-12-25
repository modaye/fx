"""跨越封网示意图导出为 Word。"""

from __future__ import annotations

from io import BytesIO

from docx import Document
from docx.enum.text import WD_ALIGN_PARAGRAPH
from docx.shared import Mm, Pt
from loguru import logger

_LOG = "[crossing-net]"

#: Word 插图默认像素尺寸（宽高比 1.5，便于版心排版）
EXPORT_IMAGE_WIDTH = 1920
EXPORT_IMAGE_HEIGHT = 1280


def build_crossing_net_docx(
    *,
    title: str,
    png_bytes: bytes,
    caption: str = "",
) -> bytes:
    """生成仅含标题与示意图的 docx（窄页边距，便于塞进方案页）。"""
    doc = Document()
    for section in doc.sections:
        section.top_margin = Mm(12)
        section.bottom_margin = Mm(12)
        section.left_margin = Mm(12)
        section.right_margin = Mm(12)
        # A4
        section.page_width = Mm(210)
        section.page_height = Mm(297)

    heading = doc.add_paragraph()
    heading.alignment = WD_ALIGN_PARAGRAPH.CENTER
    run = heading.add_run(title.strip() or "封网示意图")
    run.bold = True
    run.font.size = Pt(14)

    if not png_bytes:
        raise ValueError("示意图图片为空")

    # 版心约 186mm，留一点余量
    doc.add_picture(BytesIO(png_bytes), width=Mm(180))
    # 居中图片所在段
    if doc.paragraphs:
        last = doc.paragraphs[-1]
        last.alignment = WD_ALIGN_PARAGRAPH.CENTER

    if caption.strip():
        cap = doc.add_paragraph()
        cap.alignment = WD_ALIGN_PARAGRAPH.CENTER
        cap_run = cap.add_run(caption.strip())
        cap_run.font.size = Pt(9)

    out = BytesIO()
    doc.save(out)
    payload = out.getvalue()
    logger.info("{} 生成 Word 示意图 {} bytes title={}", _LOG, len(payload), title)
    return payload


def grab_widget_png(widget: object) -> bytes:
    """把 Qt 控件抓成 PNG 字节（需在 GUI 线程调用）。

    会反映当前屏幕上的缩放与裁剪；导出示意图请优先用
    :func:`render_canvas_png`，避免改动用户视口。
    """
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
    """离屏渲染 CAD 画布为 PNG，不缩放、不刷新当前视口。

    # 参数
    - `canvas`: ``CadCanvas`` 或带 ``render_to_image`` / ``viewport`` 的控件
    - `paper_background`: True 时导出用白底（不改界面上的背景开关）

    # 返回
    PNG 字节。
    """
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


__all__ = [
    "EXPORT_IMAGE_HEIGHT",
    "EXPORT_IMAGE_WIDTH",
    "build_crossing_net_docx",
    "grab_widget_png",
    "render_canvas_png",
]
