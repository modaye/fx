"""设施拖拽用的符号图标和 MIME。

图例列表已经承担原来符号面板的落点入口。这里只保留拖拽格式和把符号画成图标的方法，
画布、出图页和图例共用同一套，不再另做一块独立面板。

拖拽携带的是**符号 key**（纯文本），不是图片。画布收到 key 后自己去符号库查，
这样拖拽过程不用序列化 ``QPixmap``，也不会因为跨进程拖放把图片搞坏。
格式里带一个私有前缀，避免从别处拖进来一段文字也被当成符号。
"""

from __future__ import annotations

from PySide6.QtCore import Qt
from PySide6.QtGui import QIcon, QPainter, QPixmap

from fx.features.map.infrastructure.map_annotations.model import SymbolDefinition
from fx.features.map.drawing.annotation_painter import builtin_icon_name, icon_geometry

__all__ = ["SYMBOL_MIME_TYPE", "symbol_icon"]

#: 拖拽携带的 MIME 类型。带 ``x-fx-`` 前缀，避免和别处的纯文本拖放混淆。
SYMBOL_MIME_TYPE = "application/x-fx-map-symbol"


def symbol_icon(symbol: SymbolDefinition, size: int) -> QIcon:
    """
    把符号渲染成 ``QIcon``。

    自定义符号直接用图片；内置符号按 :func:`icon_geometry` 画，
    这样图例里的小图标和画布上、导出图里的图标是同一个形状。

    参数:
        symbol: 符号定义。
        size: 图标边长像素。

    返回:
        可用于列表与按钮的图标。
    """
    pixmap = QPixmap(size, size)
    pixmap.fill(Qt.GlobalColor.transparent)
    painter = QPainter(pixmap)
    try:
        painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        if symbol.image_path:
            from PySide6.QtGui import QImage

            image = QImage(symbol.image_path)
            if not image.isNull():
                scaled = image.scaled(
                    size,
                    size,
                    Qt.AspectRatioMode.KeepAspectRatio,
                    Qt.TransformationMode.SmoothTransformation,
                )
                painter.drawImage(
                    (size - scaled.width()) / 2,
                    (size - scaled.height()) / 2,
                    scaled,
                )
                return QIcon(pixmap)
        from PySide6.QtCore import QRectF
        from PySide6.QtGui import QColor, QPen

        rect = QRectF(1, 1, size - 2, size - 2)
        color = QColor(symbol.color)
        for path, fill, outlined in icon_geometry(builtin_icon_name(symbol), rect, color):
            painter.setPen(QPen(fill.darker(150), max(size * 0.045, 0.8)) if outlined else Qt.PenStyle.NoPen)
            painter.setBrush(fill)
            painter.drawPath(path)
    finally:
        painter.end()
    return QIcon(pixmap)
