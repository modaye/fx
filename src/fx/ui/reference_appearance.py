"""引用目录和它投影出来的行，在树上、表格里怎么跟普通文件夹区分开。"""

from __future__ import annotations

from PySide6.QtGui import QColor

from fx.domain.reference_directory import spec_from_extra
from fx.services.reference_directory import ReferenceDirectoryService
from fx.services.virtual_fs import VirtualFsService

REFERENCE_FOLDER_COLOR = QColor("#6A1B9A")
PROJECTION_TEXT_COLOR = QColor("#1565C0")
PROJECTION_BANNER_BG = "#F3E5F5"
PROJECTION_TOOLTIP = (
    "引用\n"
    "检查、导出等操作会处理原文件。\n"
    "不能在引用目录里移动、改名或删除这一项。"
)


def reference_folder_tooltip(vfs: VirtualFsService, extra: dict) -> str:
    """引用目录节点的悬停说明。"""
    spec = spec_from_extra(extra)
    if spec is None:
        return "引用目录"
    return ReferenceDirectoryService(vfs).describe(spec)


__all__ = [
    "PROJECTION_BANNER_BG",
    "PROJECTION_TEXT_COLOR",
    "PROJECTION_TOOLTIP",
    "REFERENCE_FOLDER_COLOR",
    "reference_folder_tooltip",
]
