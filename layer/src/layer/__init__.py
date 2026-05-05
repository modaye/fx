"""Word → 双层 PDF（layer）：Word COM 导出 + 页面栅格化 + OCR 透明文本层。"""

from .core import get_ocr_engine, resolve_paddleocr_exe, run_task


def main(file, dpi=300, output_path=None):
    return run_task(file, dpi, output_path=output_path)


__all__ = ["main", "run_task", "resolve_paddleocr_exe", "get_ocr_engine"]
