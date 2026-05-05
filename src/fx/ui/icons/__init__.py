"""统一 SVG 图标：菜单、工具栏与虚拟文件树共用。"""

from __future__ import annotations

from fx.ui.icons.catalog import Icons
from fx.ui.icons.render import icon_from_svg_bytes, icon_from_svg_path, icon_from_svg_string

__all__ = [
    "Icons",
    "icon_from_svg_bytes",
    "icon_from_svg_path",
    "icon_from_svg_string",
]
