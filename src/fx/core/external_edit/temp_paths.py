"""外部编辑临时文件的前缀白名单与路径键。

监听器和调用方用同一套归一化规则判断「是不是同一份临时副本」。
本模块不依赖 Qt。
"""

from __future__ import annotations

import os
from pathlib import Path

# 与 system_open.write_temp_copy 及各调用方 ``prefix=`` 对齐
ALLOWED_TEMP_PREFIXES: tuple[str, ...] = (
    "fx_open_",
    "fx_docx_",
    "fx_pdf_",
    "fx_docact_",
    "fx_layer_double_",
    "fx_docx2pdf_",
    "fx_xlsx_open_",
)


def is_allowed_temp_prefix(prefix: str) -> bool:
    """打开外部编辑时，临时文件前缀必须属于监听白名单。"""
    return prefix in ALLOWED_TEMP_PREFIXES


def normalize_watch_key(path: str | Path) -> str:
    """
    Windows 下用 normcase 统一键，避免登记和轮询的大小写不一致。

    同时去掉 ``\\\\?\\`` 长路径前缀。
    """
    try:
        text = str(Path(path).resolve())
    except OSError:
        text = str(path)
    if os.name == "nt":
        if text.startswith("\\\\?\\"):
            text = text[4:]
            if text.upper().startswith("UNC\\"):
                text = "\\" + text[3:]
        text = os.path.normcase(text)
    return text


def watch_key(path: str | Path) -> str:
    """公开的路径归一化键：调用方比对「同一文件」时使用，保证与监听器一致。"""
    try:
        return normalize_watch_key(Path(path).resolve())
    except OSError:
        return normalize_watch_key(path)


def filename_matches_registered_prefix(name: str) -> bool:
    """临时文件名是否属于监听白名单。"""
    return any(name.startswith(prefix) for prefix in ALLOWED_TEMP_PREFIXES)


__all__ = [
    "ALLOWED_TEMP_PREFIXES",
    "filename_matches_registered_prefix",
    "is_allowed_temp_prefix",
    "normalize_watch_key",
    "watch_key",
]
