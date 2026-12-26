"""
语义化 SVG 图标目录：工具栏 / 上下文菜单 / 文件树可共用同一套笔画风格。

配色与路径参考项目内既有设计（蓝灰主色 + 语义强调色）。
"""

from __future__ import annotations

from pathlib import Path

from PySide6.QtGui import QIcon

from fx.ui.icons.render import icon_from_svg_path, icon_from_svg_string

# --- 色板（与浅色 QSS 协调）---
_C = "#546E7A"  # Blue Grey 600，默认描边
_FOLDER = "#FF8F00"
_DELETE = "#D32F2F"
_ACC_BLUE = "#1565C0"
_ACC_GREEN = "#2E7D32"
_ACC_ORANGE = "#EF6C00"
_ACC_RED = "#C62828"
_PY = "#3776AB"


def _resources_icons_dir() -> Path:
    """``fx.resources.icons`` 目录（包内资源）。"""
    return Path(__file__).resolve().parent.parent.parent / "resources" / "icons"


_DATA_SVG = _resources_icons_dir() / "data.svg"


class Icons:
    """
    静态图标工厂：返回可多尺寸缩放的 ``QIcon``。

    ``TOOLBAR_PX`` 可作为 QAction 的推荐展示逻辑尺寸参考。
    """

    TOOLBAR_PX: int = 18

    # -- 数据 / 导入 --

    @staticmethod
    def import_file() -> QIcon:
        """导入单个文件（文档 + 加号）。"""
        return icon_from_svg_string(
            f'''<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 24 24" fill="none"
            stroke="{_C}" stroke-width="2" stroke-linecap="round" stroke-linejoin="round">
            <path d="M14 2H6a2 2 0 0 0-2 2v16a2 2 0 0 0 2 2h12a2 2 0 0 0 2-2V8z"/>
            <polyline points="14 2 14 8 20 8"/>
            <line x1="12" y1="18" x2="12" y2="12"/>
            <line x1="9" y1="15" x2="15" y2="15"/>
        </svg>'''
        )

    @staticmethod
    def import_folder() -> QIcon:
        """导入文件夹（目录 + 向下箭头）。"""
        return icon_from_svg_string(
            f'''<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 24 24" fill="none"
            stroke="{_C}" stroke-width="2" stroke-linecap="round" stroke-linejoin="round">
            <path d="M22 19a2 2 0 0 1-2 2H4a2 2 0 0 1-2-2V5a2 2 0 0 1 2-2h5l2 3h9a2 2 0 0 1 2 2z"/>
            <line x1="12" y1="11" x2="12" y2="17"/>
            <polyline points="9 14 12 17 15 14"/>
        </svg>'''
        )

    @staticmethod
    def data_file() -> QIcon:
        """表格 / 数据类文件（优先包内 ``data.svg``，缺失时用内联降级）。"""
        if _DATA_SVG.is_file():
            return icon_from_svg_path(_DATA_SVG)
        return icon_from_svg_string(
            f'''<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 24 24" fill="none"
            stroke="{_C}" stroke-width="2" stroke-linecap="round" stroke-linejoin="round">
            <rect x="3" y="3" width="18" height="18" rx="2"/>
            <line x1="3" y1="9" x2="21" y2="9"/>
            <line x1="3" y1="15" x2="21" y2="15"/>
            <line x1="9" y1="3" x2="9" y2="21"/>
            <line x1="15" y1="3" x2="15" y2="21"/>
        </svg>'''
        )

    @staticmethod
    def save() -> QIcon:
        """另存为 / 保存到磁盘。"""
        return icon_from_svg_string(
            f'''<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 24 24" fill="none"
            stroke="{_C}" stroke-width="2" stroke-linecap="round" stroke-linejoin="round">
            <path d="M19 21H5a2 2 0 0 1-2-2V5a2 2 0 0 1 2-2h11l5 5v11a2 2 0 0 1-2 2z"/>
            <polyline points="17 21 17 13 7 13 7 21"/>
            <polyline points="7 3 7 8 15 8"/>
        </svg>'''
        )

    # -- 树与菜单通用 --

    @staticmethod
    def new_folder() -> QIcon:
        return icon_from_svg_string(
            f'''<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 24 24" fill="none"
            stroke="{_C}" stroke-width="2" stroke-linecap="round" stroke-linejoin="round">
            <path d="M22 19a2 2 0 0 1-2 2H4a2 2 0 0 1-2-2V5a2 2 0 0 1 2-2h5l2 3h9a2 2 0 0 1 2 2z"/>
            <line x1="12" y1="11" x2="12" y2="17"/>
            <line x1="9" y1="14" x2="15" y2="14"/>
        </svg>'''
        )

    @staticmethod
    def new_file() -> QIcon:
        return icon_from_svg_string(
            f'''<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 24 24" fill="none"
            stroke="{_C}" stroke-width="2" stroke-linecap="round" stroke-linejoin="round">
            <path d="M14 2H6a2 2 0 0 0-2 2v16a2 2 0 0 0 2 2h12a2 2 0 0 0 2-2V8z"/>
            <polyline points="14 2 14 8 20 8"/>
            <line x1="9" y1="15" x2="15" y2="15"/>
            <line x1="12" y1="12" x2="12" y2="18"/>
        </svg>'''
        )

    @staticmethod
    def refresh() -> QIcon:
        return icon_from_svg_string(
            f'''<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 24 24" fill="none"
            stroke="{_C}" stroke-width="2" stroke-linecap="round" stroke-linejoin="round">
            <polyline points="23 4 23 10 17 10"/>
            <path d="M20.49 15a9 9 0 1 1-2.12-9.36L23 10"/>
        </svg>'''
        )

    @staticmethod
    def split_right() -> QIcon:
        """左右分栏。"""
        return icon_from_svg_string(
            f'''<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 24 24" fill="none"
            stroke="{_C}" stroke-width="2" stroke-linecap="round" stroke-linejoin="round">
            <rect x="3" y="4" width="18" height="16" rx="2"/>
            <line x1="12" y1="4" x2="12" y2="20"/>
        </svg>'''
        )

    @staticmethod
    def split_down() -> QIcon:
        """上下分栏。"""
        return icon_from_svg_string(
            f'''<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 24 24" fill="none"
            stroke="{_C}" stroke-width="2" stroke-linecap="round" stroke-linejoin="round">
            <rect x="3" y="4" width="18" height="16" rx="2"/>
            <line x1="3" y1="12" x2="21" y2="12"/>
        </svg>'''
        )

    @staticmethod
    def navigation_panel() -> QIcon:
        """导航面板（九宫格快捷入口）。"""
        return icon_from_svg_string(
            f'''<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 24 24" fill="none"
            stroke="{_ACC_BLUE}" stroke-width="2" stroke-linecap="round" stroke-linejoin="round">
            <rect x="3" y="3" width="7" height="7" rx="1"/>
            <rect x="14" y="3" width="7" height="7" rx="1"/>
            <rect x="3" y="14" width="7" height="7" rx="1"/>
            <rect x="14" y="14" width="7" height="7" rx="1"/>
        </svg>'''
        )

    @staticmethod
    def batch_generation_tasks() -> QIcon:
        """批量生成 / 任务列表（文档 + 列表线与勾选感）。"""
        return icon_from_svg_string(
            f'''<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 24 24" fill="none"
            stroke="{_ACC_GREEN}" stroke-width="2" stroke-linecap="round" stroke-linejoin="round">
            <path d="M14 2H6a2 2 0 0 0-2 2v16a2 2 0 0 0 2 2h12a2 2 0 0 0 2-2V8z"/>
            <polyline points="14 2 14 8 20 8"/>
            <line x1="8" y1="13" x2="16" y2="13"/>
            <line x1="8" y1="17" x2="14" y2="17"/>
            <path d="M9 9h1"/>
        </svg>'''
        )

    @staticmethod
    def rename() -> QIcon:
        return icon_from_svg_string(
            f'''<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 24 24" fill="none"
            stroke="{_C}" stroke-width="2" stroke-linecap="round" stroke-linejoin="round">
            <path d="M11 4H4a2 2 0 0 0-2 2v14a2 2 0 0 0 2 2h14a2 2 0 0 0 2-2v-7"/>
            <path d="M18.5 2.5a2.121 2.121 0 0 1 3 3L12 15l-4 1 1-4 9.5-9.5z"/>
        </svg>'''
        )

    @staticmethod
    def delete() -> QIcon:
        return icon_from_svg_string(
            f'''<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 24 24" fill="none"
            stroke="{_DELETE}" stroke-width="2" stroke-linecap="round" stroke-linejoin="round">
            <polyline points="3 6 5 6 21 6"/>
            <path d="M19 6v14a2 2 0 0 1-2 2H7a2 2 0 0 1-2-2V6m3 0V4a2 2 0 0 1 2-2h4a2 2 0 0 1 2 2v2"/>
        </svg>'''
        )

    @staticmethod
    def open_default() -> QIcon:
        """使用系统默认程序打开（箭头自框中伸出）。"""
        return icon_from_svg_string(
            f'''<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 24 24" fill="none"
            stroke="{_C}" stroke-width="2" stroke-linecap="round" stroke-linejoin="round">
            <path d="M18 13v6a2 2 0 0 1-2 2H6a2 2 0 0 1-2-2V8a2 2 0 0 1 2-2h6"/>
            <polyline points="15 3 21 3 21 9"/>
            <line x1="10" y1="14" x2="21" y2="3"/>
        </svg>'''
        )

    @staticmethod
    def help_info() -> QIcon:
        return icon_from_svg_string(
            f'''<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 24 24" fill="none"
            stroke="{_C}" stroke-width="2" stroke-linecap="round" stroke-linejoin="round">
            <circle cx="12" cy="12" r="10"/>
            <path d="M9.09 9a3 3 0 0 1 5.83 1c0 2-3 3-3 3"/>
            <line x1="12" y1="17" x2="12.01" y2="17"/>
        </svg>'''
        )

    @staticmethod
    def folder() -> QIcon:
        return icon_from_svg_string(
            f'''<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 24 24" fill="none"
            stroke="{_FOLDER}" stroke-width="2" stroke-linecap="round" stroke-linejoin="round">
            <path d="M22 19a2 2 0 0 1-2 2H4a2 2 0 0 1-2-2V5a2 2 0 0 1 2-2h5l2 3h9a2 2 0 0 1 2 2z"/>
        </svg>'''
        )

    @staticmethod
    def reference_folder() -> QIcon:
        """引用目录：紫色文件夹加链接箭头，和普通橙色文件夹区分开。"""
        return icon_from_svg_string(
            '''<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 24 24" fill="none"
            stroke="#6A1B9A" stroke-width="2" stroke-linecap="round" stroke-linejoin="round">
            <path d="M22 19a2 2 0 0 1-2 2H4a2 2 0 0 1-2-2V5a2 2 0 0 1 2-2h5l2 3h9a2 2 0 0 1 2 2z"/>
            <path d="M10 13h4"/>
            <path d="M13 11l2 2-2 2"/>
        </svg>'''
        )

    # -- 地图要素（奥维预览对象树）--

    @staticmethod
    def map_folder() -> QIcon:
        """地图对象树里的文件夹。用橙色与文件树一致，一眼能认出是可展开的分组。"""
        return Icons.folder()

    @staticmethod
    def map_point() -> QIcon:
        """点标记（塔位、跨越点）。"""
        return icon_from_svg_string(
            f'''<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 24 24" fill="none"
            stroke="{_ACC_RED}" stroke-width="2" stroke-linecap="round" stroke-linejoin="round">
            <circle cx="12" cy="12" r="3.2" fill="{_ACC_RED}"/>
            <circle cx="12" cy="12" r="8"/>
        </svg>'''
        )

    @staticmethod
    def map_line() -> QIcon:
        """折线、导线、轨迹。"""
        return icon_from_svg_string(
            f'''<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 24 24" fill="none"
            stroke="{_ACC_BLUE}" stroke-width="2" stroke-linecap="round" stroke-linejoin="round">
            <polyline points="3 17 9 8 14 13 21 5"/>
            <circle cx="3" cy="17" r="1.6" fill="{_ACC_BLUE}"/>
            <circle cx="21" cy="5" r="1.6" fill="{_ACC_BLUE}"/>
        </svg>'''
        )

    @staticmethod
    def map_area() -> QIcon:
        """闭合面（砍伐范围、占地范围）。"""
        return icon_from_svg_string(
            f'''<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 24 24" fill="none"
            stroke="{_ACC_GREEN}" stroke-width="2" stroke-linecap="round" stroke-linejoin="round">
            <path d="M4 8l7-4 9 5-3 10-9 1z" fill="{_ACC_GREEN}" fill-opacity="0.18"/>
        </svg>'''
        )

    # -- 按扩展名 --

    @staticmethod
    def file_docx() -> QIcon:
        return icon_from_svg_string(
            f'''<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 24 24" fill="none"
            stroke="{_ACC_BLUE}" stroke-width="2" stroke-linecap="round" stroke-linejoin="round">
            <path d="M14 2H6a2 2 0 0 0-2 2v16a2 2 0 0 0 2 2h12a2 2 0 0 0 2-2V8z"/>
            <polyline points="14 2 14 8 20 8"/>
            <line x1="8" y1="13" x2="16" y2="13"/>
            <line x1="8" y1="17" x2="16" y2="17"/>
        </svg>'''
        )

    @staticmethod
    def file_docx_damaged() -> QIcon:
        """校验失败或无法打开的 Word：红描边 + 警示折线。"""
        return icon_from_svg_string(
            f'''<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 24 24" fill="none"
            stroke="{_ACC_RED}" stroke-width="2" stroke-linecap="round" stroke-linejoin="round">
            <path d="M14 2H6a2 2 0 0 0-2 2v16a2 2 0 0 0 2 2h12a2 2 0 0 0 2-2V8z"/>
            <polyline points="14 2 14 8 20 8"/>
            <line x1="8" y1="13" x2="16" y2="13"/>
            <line x1="8" y1="17" x2="12" y2="17"/>
            <path d="M10 20l4-6"/>
        </svg>'''
        )

    @staticmethod
    def file_xlsx() -> QIcon:
        return icon_from_svg_string(
            f'''<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 24 24" fill="none"
            stroke="{_ACC_GREEN}" stroke-width="2" stroke-linecap="round" stroke-linejoin="round">
            <rect x="3" y="3" width="18" height="18" rx="2"/>
            <line x1="3" y1="9" x2="21" y2="9"/>
            <line x1="3" y1="15" x2="21" y2="15"/>
            <line x1="9" y1="3" x2="9" y2="21"/>
        </svg>'''
        )

    @staticmethod
    def file_cad() -> QIcon:
        """CAD 图纸（DWG/DXF）：用制图三角板与圆表现工程图。"""
        return icon_from_svg_string(
            f'''<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 24 24" fill="none"
            stroke="{_ACC_BLUE}" stroke-width="2" stroke-linecap="round" stroke-linejoin="round">
            <path d="M14 2H6a2 2 0 0 0-2 2v16a2 2 0 0 0 2 2h12a2 2 0 0 0 2-2V8z"/>
            <polyline points="14 2 14 8 20 8"/>
            <path d="M8 12l6 7"/>
            <path d="M8 19h6"/>
            <circle cx="9" cy="11" r="1.6"/>
        </svg>'''
        )

    @staticmethod
    def file_pdf() -> QIcon:
        return icon_from_svg_string(
            f'''<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 24 24" fill="none"
            stroke="{_ACC_ORANGE}" stroke-width="2" stroke-linecap="round" stroke-linejoin="round">
            <path d="M14 2H6a2 2 0 0 0-2 2v16a2 2 0 0 0 2 2h12a2 2 0 0 0 2-2V8z"/>
            <polyline points="14 2 14 8 20 8"/>
            <path d="M8 16h2a2 2 0 0 0 0-4H8v8"/>
            <path d="M14 20v-8h1.5a2.5 2.5 0 0 1 0 5H14"/>
        </svg>'''
        )

    @staticmethod
    def file_text() -> QIcon:
        return icon_from_svg_string(
            f'''<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 24 24" fill="none"
            stroke="{_C}" stroke-width="2" stroke-linecap="round" stroke-linejoin="round">
            <path d="M14 2H6a2 2 0 0 0-2 2v16a2 2 0 0 0 2 2h12a2 2 0 0 0 2-2V8z"/>
            <polyline points="14 2 14 8 20 8"/>
            <line x1="8" y1="13" x2="16" y2="13"/>
            <line x1="8" y1="17" x2="16" y2="17"/>
        </svg>'''
        )

    @staticmethod
    def file_python() -> QIcon:
        return icon_from_svg_string(
            f'''<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 24 24" fill="none"
            stroke="{_PY}" stroke-width="2" stroke-linecap="round" stroke-linejoin="round">
            <path d="M14 2H6a2 2 0 0 0-2 2v16a2 2 0 0 0 2 2h12a2 2 0 0 0 2-2V8z"/>
            <polyline points="14 2 14 8 20 8"/>
            <path d="M10 13h4"/>
            <path d="M10 17h4"/>
            <circle cx="9" cy="10" r="1"/>
            <circle cx="15" cy="10" r="1"/>
        </svg>'''
        )
