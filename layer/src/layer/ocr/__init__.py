"""OCR 引擎封装。使用 oar-ocr-json，可切换模型尺寸与 worker 数。"""

from layer.ocr.engine import (
    configure_ocr,
    effective_ocr_workers,
    lock,
    map_ocr,
    ocr_image,
    ocr_many,
    reset_ocr_engines,
)

__all__ = [
    "configure_ocr",
    "effective_ocr_workers",
    "lock",
    "map_ocr",
    "ocr_image",
    "ocr_many",
    "reset_ocr_engines",
]
