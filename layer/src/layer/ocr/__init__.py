"""OCR 引擎封装（PaddleOCR-json，懒加载）。"""

from layer.ocr.engine import get_ocr_engine, lock, ocr_image

__all__ = ["get_ocr_engine", "lock", "ocr_image"]
