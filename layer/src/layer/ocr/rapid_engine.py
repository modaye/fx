"""RapidOCR 适配器：进程内 ONNX 推理，输出与 PaddleOCR-json 相同的三字段。

检测和识别使用 PP-OCRv6 medium。medium 比随包装默认的 small 更大，
首次运行会把模型下载到 rapidocr 的模型目录。识别失败由调用方决定是否退回旧引擎。
"""

from __future__ import annotations

import base64
import binascii
from threading import Lock
from typing import Any

from loguru import logger

__all__ = [
    "RapidOcrError",
    "recognize_rapid",
    "rows_from_rapid_result",
]

_engine: Any = None
_engine_lock = Lock()


class RapidOcrError(RuntimeError):
    """RapidOCR 未能完成识别（未安装、模型加载失败或推理异常）。"""


def recognize_rapid(image_data: str | bytes) -> list[dict]:
    """
    用 RapidOCR 识别一张图。

    Args:
        image_data: 图片字节，或 base64 字符串（与 :func:`layer.ocr.engine.ocr_image` 一致）。

    Returns:
        ``{"box", "score", "text"}`` 列表。没有文字时返回空列表。

    Raises:
        RapidOcrError: 引擎不可用或推理失败。空结果不是失败。
    """
    try:
        payload = _as_bytes(image_data)
        result = _get_engine()(payload)
    except RapidOcrError:
        raise
    except Exception as exc:
        raise RapidOcrError(str(exc)) from exc
    return rows_from_rapid_result(result)


def rows_from_rapid_result(result: Any) -> list[dict]:
    """
    把 RapidOCR 的输出转成 PaddleOCR-json 风格的行。

    ``result`` 需要有 ``boxes`` / ``txts`` / ``scores``。三者缺一、或没有文字时返回空列表。
    分数过滤由 RapidOCR 自己的 ``text_score`` 完成，这里不再设第二道门槛。
    """
    boxes = getattr(result, "boxes", None)
    texts = getattr(result, "txts", None)
    scores = getattr(result, "scores", None)
    if boxes is None or texts is None or scores is None:
        return []

    rows: list[dict] = []
    for box, text, score in zip(boxes, texts, scores, strict=False):
        content = str(text).strip()
        if not content:
            continue
        points = _box_points(box)
        if not points:
            continue
        try:
            confidence = float(score)
        except (TypeError, ValueError):
            confidence = 0.0
        rows.append({"box": points, "score": confidence, "text": content})
    return rows


def _get_engine() -> Any:
    """延迟加载 RapidOCR，检测和识别都用 PP-OCRv6 medium。"""
    global _engine
    if _engine is not None:
        return _engine
    with _engine_lock:
        if _engine is not None:
            return _engine
        try:
            from rapidocr import ModelType, OCRVersion, RapidOCR
        except ImportError as exc:
            raise RapidOcrError("未安装 rapidocr") from exc
        logger.info("正在加载 RapidOCR（PP-OCRv6 medium）")
        _engine = RapidOCR(
            params={
                "Det.ocr_version": OCRVersion.PPOCRV6,
                "Det.model_type": ModelType.MEDIUM,
                "Rec.ocr_version": OCRVersion.PPOCRV6,
                "Rec.model_type": ModelType.MEDIUM,
            }
        )
        return _engine


def _as_bytes(image_data: str | bytes) -> bytes:
    """统一成图片字节。字符串按 base64 解码，与旧引擎的入参约定一致。"""
    if isinstance(image_data, bytes):
        return image_data
    try:
        return base64.b64decode(image_data, validate=True)
    except (binascii.Error, ValueError) as exc:
        raise RapidOcrError("图片不是合法的 base64") from exc


def _box_points(box: Any) -> list[list[float]]:
    """四点框转成 ``[[x, y], ...]``。无法解析时返回空列表。"""
    points: list[list[float]] = []
    try:
        for point in box:
            points.append([float(point[0]), float(point[1])])
    except (TypeError, ValueError, IndexError):
        return []
    return points if len(points) >= 2 else []
