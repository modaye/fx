"""跨会话的 Qt 设置（QSettings 持久化），供「导出文件设置」「文件冲突设置」等对话框读写。"""

from __future__ import annotations

from PySide6.QtCore import QSettings

from fx.domain.file_conflict import FileConflictStrategy, normalize_file_conflict_strategy

_SETTINGS_KEY_FILE_CONFLICT = "preferences/file_conflict_strategy"
_SETTINGS_KEY_SAVE_AS_REVEAL = "preferences/save_as_reveal_in_explorer"
_SETTINGS_KEY_LAYER_DOUBLE_PDF_DPI = "preferences/layer_double_pdf_dpi"
_DEFAULT_LAYER_DOUBLE_PDF_DPI = 300


def read_file_conflict_strategy() -> str:
    """
    读取全局「文件名冲突」策略：``overwrite`` | ``auto_rename`` | ``skip``。

    应用于新建文件/文件夹、本地导入、数据导入、合并写入、批量 Word 生成等路径。
    """
    settings = QSettings()
    raw = settings.value(_SETTINGS_KEY_FILE_CONFLICT, FileConflictStrategy.AUTO_RENAME)
    return normalize_file_conflict_strategy(None if raw is None else str(raw))


def write_file_conflict_strategy(value: str) -> None:
    """持久化全局文件名冲突策略。"""
    settings = QSettings()
    settings.setValue(_SETTINGS_KEY_FILE_CONFLICT, normalize_file_conflict_strategy(value))


def read_save_as_reveal_in_explorer() -> bool:
    """另存为到本机成功后，是否在文件管理器中选中该文件（默认关闭）。"""
    settings = QSettings()
    raw = settings.value(_SETTINGS_KEY_SAVE_AS_REVEAL, False)
    if raw in (True, "true", "1", 1, "on", "yes"):
        return True
    if raw in (False, "false", "0", 0, "off", "no", ""):
        return False
    return bool(raw)


def write_save_as_reveal_in_explorer(value: bool) -> None:
    """持久化「另存为后选中文件」选项。"""
    settings = QSettings()
    settings.setValue(_SETTINGS_KEY_SAVE_AS_REVEAL, bool(value))


def read_layer_double_pdf_dpi() -> int:
    """读取双层 PDF 转换的栅格化 DPI（默认 300，限制在 72–1200）。"""
    settings = QSettings()
    raw = settings.value(_SETTINGS_KEY_LAYER_DOUBLE_PDF_DPI, _DEFAULT_LAYER_DOUBLE_PDF_DPI)
    try:
        return max(72, min(1200, int(str(raw).strip())))
    except (TypeError, ValueError):
        return _DEFAULT_LAYER_DOUBLE_PDF_DPI


def write_layer_double_pdf_dpi(value: int) -> None:
    """持久化双层 PDF 转换 DPI。"""
    settings = QSettings()
    settings.setValue(_SETTINGS_KEY_LAYER_DOUBLE_PDF_DPI, max(72, min(1200, int(value))))


__all__ = [
    "read_file_conflict_strategy",
    "read_layer_double_pdf_dpi",
    "read_save_as_reveal_in_explorer",
    "write_file_conflict_strategy",
    "write_layer_double_pdf_dpi",
    "write_save_as_reveal_in_explorer",
]
