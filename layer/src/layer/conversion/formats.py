"""支持的源文档格式定义。"""

from __future__ import annotations

import pathlib

# .docm 为 fx 侧已支持的 Word 宏文档扩展名
WORD_EXTENSIONS = frozenset({".docx", ".docm"})
EXCEL_EXTENSIONS = frozenset({".xlsx", ".xls", ".xlsm"})
SUPPORTED_EXTENSIONS = WORD_EXTENSIONS | EXCEL_EXTENSIONS

FILE_TYPE_LABELS = {
    ".docx": "Word",
    ".docm": "Word",
    ".xlsx": "Excel",
    ".xls": "Excel",
    ".xlsm": "Excel",
}

FILE_DIALOG_FILTER = (
    "支持的文件 (*.docx *.docm *.xlsx *.xls *.xlsm);;"
    "Word 文档 (*.docx *.docm);;"
    "Excel 工作簿 (*.xlsx *.xls *.xlsm)"
)


def get_extension(path: str | pathlib.Path) -> str:
    """返回小写文件扩展名。"""
    return pathlib.Path(path).suffix.lower()


def is_supported(path: str | pathlib.Path) -> bool:
    """判断文件是否为支持的源格式。"""
    return get_extension(path) in SUPPORTED_EXTENSIONS


def get_file_type_label(path: str | pathlib.Path) -> str:
    """返回文件类型显示名称。"""
    return FILE_TYPE_LABELS.get(get_extension(path), "未知")


def is_word(path: str | pathlib.Path) -> bool:
    """判断是否为 Word 源文件。"""
    return get_extension(path) in WORD_EXTENSIONS


def is_excel(path: str | pathlib.Path) -> bool:
    """判断是否为 Excel 源文件。"""
    return get_extension(path) in EXCEL_EXTENSIONS


__all__ = [
    "EXCEL_EXTENSIONS",
    "FILE_DIALOG_FILTER",
    "FILE_TYPE_LABELS",
    "SUPPORTED_EXTENSIONS",
    "WORD_EXTENSIONS",
    "get_extension",
    "get_file_type_label",
    "is_excel",
    "is_supported",
    "is_word",
]
