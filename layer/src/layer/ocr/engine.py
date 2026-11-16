"""OCR 引擎入口：默认 RapidOCR，可用环境变量切回 PaddleOCR-json。

两个后端都返回 ``{"box", "score", "text"}``。证件扫描、信息提取和双层 PDF
只依赖这个形状，因此换引擎不必改调用方。

``LAYER_OCR_BACKEND``：

- 未设置、``rapidocr`` 或 ``rapid``：进程内 RapidOCR，PP-OCRv6 medium。首次使用会下载模型；
- ``paddle``：PaddleOCR-json 1.4.1，模型是 PP-OCRv3。

RapidOCR 初始化或推理失败时退回 PaddleOCR-json，避免一次识别直接变成空结果。
"""

from __future__ import annotations

import os
from threading import Lock

from loguru import logger

from layer.ocr.ppocr_api import GetOcrApi
from layer.paths import resolve_paddleocr_exe

_ocr_engine = None
lock = Lock()

OCR_BACKEND_ENV = "LAYER_OCR_BACKEND"
"""选择 OCR 后端的环境变量名。"""

DEFAULT_OCR_BACKEND = "rapidocr"
"""未设置环境变量时使用的后端。"""


def selected_ocr_backend(env_value: str | None = None) -> str:
    """
    解析当前应使用的后端名。

    Returns:
        ``"rapidocr"`` 或 ``"paddle"``。空值和无法识别的值按默认后端处理。
    """
    raw = DEFAULT_OCR_BACKEND if env_value is None else env_value
    token = raw.strip().lower()
    if token == "paddle":
        return "paddle"
    if token in {"rapid", "rapidocr"}:
        return "rapidocr"
    return DEFAULT_OCR_BACKEND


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
    backend = selected_ocr_backend(os.environ.get(OCR_BACKEND_ENV))
    if backend == "rapidocr":
        try:
            return _recognize_rapid(image_data)
        except Exception as exc:
            logger.warning("RapidOCR 不可用，改用 PaddleOCR-json: {}", exc)
    return _recognize_paddle(image_data)


def _recognize_rapid(image_data: str | bytes) -> list[dict]:
    """调用 RapidOCR。导入放在函数内，未识别时不加载 ONNX。"""
    from layer.ocr.rapid_engine import recognize_rapid

    return recognize_rapid(image_data)


def _recognize_paddle(image_data: str | bytes) -> list[dict]:
    """调用 PaddleOCR-json。异常吞掉并返回空列表，与原先的行为一致。"""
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


__all__ = [
    "DEFAULT_OCR_BACKEND",
    "OCR_BACKEND_ENV",
    "get_ocr_engine",
    "lock",
    "ocr_image",
    "selected_ocr_backend",
]
