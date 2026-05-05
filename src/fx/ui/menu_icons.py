"""
菜单 / 工具栏图标回退工具。

优先使用 :mod:`fx.ui.icons` 中的 SVG 语义图标（跨平台一致）。
本模块仅保留「主题名 + QStyle 标准像素图」回退，供未覆盖场景或第三方插件使用。
"""

from __future__ import annotations

from PySide6.QtGui import QIcon
from PySide6.QtWidgets import QStyle, QWidget


def menu_standard_icon(widget: QWidget, standard: QStyle.StandardPixmap) -> QIcon:
    """使用当前风格的标准像素图（Windows/Fusion 下通常有可靠资源）。"""
    return widget.style().standardIcon(standard)


def menu_themed_icon(widget: QWidget, theme_name: str, fallback: QStyle.StandardPixmap) -> QIcon:
    """
    优先 ``QIcon.fromTheme``；主题未提供资源时使用 ``fallback``。

    Windows 上主题常为空，此时等价于 ``menu_standard_icon``。
    """
    icon = QIcon.fromTheme(theme_name)
    if not icon.isNull():
        return icon
    return menu_standard_icon(widget, fallback)
