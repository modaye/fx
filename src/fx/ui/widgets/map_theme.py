"""地图预览与导出图共用的视觉常量。

画布和导出图必须用同一套配色，否则「屏幕上这条线是蓝的、导出的图例写着蓝、图上是绿的」
这类问题会反复出现。这里只放颜色和线宽的**定义**，不放任何绘制逻辑。
"""

from __future__ import annotations

from PySide6.QtGui import QColor

__all__ = [
    "DEFAULT_LINE_WIDTH",
    "FOLDER_PALETTE",
    "HALO_COLOR",
    "LABEL_COLOR",
    "MAP_BACKGROUND",
    "MAX_LINE_WIDTH",
    "MIN_LINE_WIDTH",
    "SELECTED_COLOR",
    "folder_color",
]

FOLDER_PALETTE: tuple[str, ...] = (
    "#1976D2",
    "#00897B",
    "#6D4C41",
    "#7B1FA2",
    "#EF6C00",
    "#C62828",
)
"""按文件夹出现顺序循环取用的线条颜色。"""

MAP_BACKGROUND = QColor("#F7F9FB")
"""画布与导出图在瓦片缺失时的底色。"""

LABEL_COLOR = QColor("#37474F")
"""标注文字颜色。"""

HALO_COLOR = QColor(255, 255, 255, 230)
"""标注白边，保证文字压在深色影像上也读得清。"""

SELECTED_COLOR = QColor("#C62828")
"""选中地物的高亮色。"""

DEFAULT_LINE_WIDTH = 1.4
"""文件没声明线宽时用的屏幕像素宽度。"""

MIN_LINE_WIDTH = 1.0
"""KML 线宽映射到屏幕时的下限。"""

MAX_LINE_WIDTH = 6.0
"""KML 线宽映射到屏幕时的上限，否则宽线会盖住整条走廊。"""


def folder_color(index: int) -> QColor:
    """
    第 ``index`` 个文件夹的线条颜色。

    参数:
        index: 文件夹在文档中的出现序号。负数或越界会自动绕回。

    返回:
        从 :data:`FOLDER_PALETTE` 循环取出的颜色。
    """
    return QColor(FOLDER_PALETTE[index % len(FOLDER_PALETTE)])
