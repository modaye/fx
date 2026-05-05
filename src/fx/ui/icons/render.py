"""
SVG → ``QIcon``：多尺寸光栅化，适配菜单与文件树在普通屏 / HiDPI 下的清晰度。
"""

from __future__ import annotations

from pathlib import Path

from PySide6.QtCore import Qt
from PySide6.QtGui import QIcon, QPainter, QPixmap
from PySide6.QtSvg import QSvgRenderer

# 逻辑像素尺寸集合：Qt 会按场景选择最接近的一档
_DEFAULT_SIZES: tuple[int, ...] = (16, 20, 24, 32)


def icon_from_svg_string(svg: str, sizes: tuple[int, ...] = _DEFAULT_SIZES) -> QIcon:
    """由行内 SVG 文本构建带多档分辨率的 ``QIcon``。"""
    return icon_from_svg_bytes(svg.encode("utf-8"), sizes=sizes)


def icon_from_svg_bytes(data: bytes, sizes: tuple[int, ...] = _DEFAULT_SIZES) -> QIcon:
    """由 UTF-8 字节构建 ``QIcon``。"""
    renderer = QSvgRenderer(data)
    if not renderer.isValid():
        return QIcon()
    return _render_icon(renderer, sizes)


def icon_from_svg_path(path: Path | str, sizes: tuple[int, ...] = _DEFAULT_SIZES) -> QIcon:
    """由磁盘上的 ``.svg`` 文件构建 ``QIcon``。"""
    p = Path(path)
    renderer = QSvgRenderer(str(p))
    if not renderer.isValid():
        return QIcon()
    return _render_icon(renderer, sizes)


def _render_icon(renderer: QSvgRenderer, sizes: tuple[int, ...]) -> QIcon:
    icon = QIcon()
    for sz in sizes:
        pm = QPixmap(sz, sz)
        pm.fill(Qt.GlobalColor.transparent)
        painter = QPainter(pm)
        renderer.render(painter)
        painter.end()
        icon.addPixmap(pm)
    return icon
