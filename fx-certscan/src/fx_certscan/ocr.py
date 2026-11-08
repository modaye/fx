"""OCR 适配：把 PaddleOCR-json 的输出转成 :class:`~fx_certscan.types.OcrLine`。

OCR 引擎由宿主注入（``ocr_callable``），因此本包不直接依赖 ``layer``：
测试可传入假引擎，宿主可用项目自带的 PaddleOCR，也可换别的实现。
"""

from __future__ import annotations

from collections.abc import Callable, Sequence
from pathlib import Path
from typing import Any

from loguru import logger

from fx_certscan.types import OcrLine, Rect

__all__ = [
    "SUPPORTED_IMAGE_SUFFIXES",
    "OcrEngine",
    "is_supported_image",
    "lines_from_paddle_rows",
]

SUPPORTED_IMAGE_SUFFIXES: frozenset[str] = frozenset(
    {".jpg", ".jpeg", ".jpe", ".png", ".bmp", ".tif", ".tiff", ".webp", ".gif", ".jfif"}
)

OcrEngine = Callable[[bytes], Sequence[dict[str, Any]]]
"""``(图片字节) -> PaddleOCR 风格的原始结果行``。"""


def is_supported_image(path: Path) -> bool:
    """是否为支持的图片格式。"""
    return path.suffix.lower() in SUPPORTED_IMAGE_SUFFIXES


def lines_from_paddle_rows(rows: Sequence[dict[str, Any]]) -> list[OcrLine]:
    """
    把 ``[{"box": [[x,y],...], "score": .., "text": ..}, ...]`` 转成 :class:`OcrLine`。

    兼容两种情况：
    - ``box`` 是四点多边形（PaddleOCR 默认）；
    - ``box`` 是 ``[x1, y1, x2, y2]`` 形式的矩形。

    无法解析坐标的行会被跳过（没有坐标就无法做版面打分），但保留其文本由调用方拼接。
    """
    out: list[OcrLine] = []
    for row in rows:
        text = str(row.get("text", "")).strip()
        if not text:
            continue
        rect = _rect_from_box(row.get("box"))
        if rect is None:
            continue
        try:
            score = float(row.get("score", 0.0))
        except (TypeError, ValueError):
            score = 0.0
        out.append(OcrLine(text=text, score=score, rect=rect))
    return out


def _rect_from_box(box: Any) -> Rect | None:
    """把 PaddleOCR 的多边形或矩形统一成 :class:`Rect`。"""
    if not box:
        return None
    try:
        if len(box) == 4 and all(isinstance(v, (int, float)) for v in box):
            x1, y1, x2, y2 = (float(v) for v in box)
            return Rect(min(x1, x2), min(y1, y2), max(x1, x2), max(y1, y2))
        points = [(float(p[0]), float(p[1])) for p in box]
    except (TypeError, ValueError, IndexError):
        logger.debug("无法解析 OCR 坐标框: {!r}", box)
        return None
    if not points:
        return None
    xs = [p[0] for p in points]
    ys = [p[1] for p in points]
    return Rect(min(xs), min(ys), max(xs), max(ys))
