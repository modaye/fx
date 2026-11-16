"""OCR 引擎封装。默认 RapidOCR，可用环境变量切回 PaddleOCR-json。"""

from layer.ocr.engine import get_ocr_engine, lock, ocr_image

__all__ = ["get_ocr_engine", "lock", "ocr_image"]
