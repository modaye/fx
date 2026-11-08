"""PaddleOCR 引擎单例与图片识别接口（首次调用时再启动子进程）。"""

from __future__ import annotations

from threading import Lock

from loguru import logger

from layer.ocr.ppocr_api import GetOcrApi
from layer.paths import resolve_paddleocr_exe

_ocr_engine = None
lock = Lock()


def get_ocr_engine():
    """
    延迟初始化 PaddleOCR-json 引擎。

    在首次需要 OCR 时再解析路径并启动子进程，避免仅导入本包却因未配置 exe 而失败。
    """
    global _ocr_engine
    if _ocr_engine is None:
        path = resolve_paddleocr_exe()
        logger.info("正在启动 PaddleOCR-json: {}", path)
        _ocr_engine = GetOcrApi(str(path))
    return _ocr_engine


def ocr_image(image_data: str | bytes) -> list[dict]:
    """
    对图片进行 OCR。

    Args:
        image_data: Base64 编码字符串或原始字节。

    Returns:
        OCR 结果列表，每项包含 ``box``、``score``、``text``。
    """
    try:
        with lock:
            engine = get_ocr_engine()
            if isinstance(image_data, bytes):
                data = engine.runBytes(image_data)
            else:
                data = engine.runBase64(image_data)
        rows = data.get("data", [])
        if not isinstance(rows, list):
            return []

        results: list[dict] = []
        for row in rows:
            text = row.get("text", "")
            score = row.get("score", 0.0)
            box = row.get("box")
            if text and score > 0.5 and box:
                results.append({"box": box, "score": score, "text": text})
        return results
    except Exception as exc:
        logger.error("OCR 识别失败: {}", exc)
        return []


__all__ = ["get_ocr_engine", "lock", "ocr_image"]
