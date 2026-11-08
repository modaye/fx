"""Office → 双层 PDF（layer）：Word/Excel COM 导出 + 页面栅格化 + OCR 透明文本层。"""

from __future__ import annotations

from layer.conversion import (
    OfficeSession,
    begin_batch,
    end_batch,
    is_excel,
    is_supported,
    is_word,
    run_task,
)
from layer.ocr.engine import get_ocr_engine
from layer.paths import resolve_paddleocr_exe


def main(file, dpi=300, output_path=None):
    """兼容旧入口：转换单个 Office 文件为双层 PDF。"""
    return run_task(file, dpi, output_path=output_path)


__all__ = [
    "OfficeSession",
    "begin_batch",
    "end_batch",
    "get_ocr_engine",
    "is_excel",
    "is_supported",
    "is_word",
    "main",
    "resolve_paddleocr_exe",
    "run_task",
]
