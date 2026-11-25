"""证件 OCR 前处理：过大原图先缩边，降低检测算量。

手机拍摄的证件常是 3000px+，有效文字区域并不需要那么高分辨率。
在送入任意后端之前按最长边限制缩放，通常比多 worker 更划算。
"""

from __future__ import annotations

import io
from typing import Final

from loguru import logger

__all__ = ["DEFAULT_OCR_MAX_SIDE", "prepare_ocr_image_bytes"]

DEFAULT_OCR_MAX_SIDE: Final[int] = 1600
"""默认最长边像素；``0`` 或负数表示不缩放。"""


def prepare_ocr_image_bytes(
    image_data: bytes,
    *,
    max_side: int = DEFAULT_OCR_MAX_SIDE,
) -> bytes:
    """
    若图片最长边超过 ``max_side``，等比缩小后以 JPEG 返回；否则原样返回。

    Args:
        image_data: 原始图片字节。
        max_side: 最长边上限；``<=0`` 时跳过处理。

    Returns:
        可直接送给 OCR 引擎的图片字节。
    """
    if max_side <= 0 or not image_data:
        return image_data
    try:
        from PIL import Image
    except ImportError:
        logger.debug("Pillow 不可用，跳过 OCR 缩边")
        return image_data

    try:
        with Image.open(io.BytesIO(image_data)) as image:
            image.load()
            width, height = image.size
            longest = max(width, height)
            if longest <= max_side:
                return image_data
            scale = max_side / float(longest)
            new_size = (max(1, int(width * scale)), max(1, int(height * scale)))
            # 证件文字边缘清晰度优先；输出 JPEG，避免 PNG 体积暴涨拖慢管道传输
            resized = image.convert("RGB").resize(new_size, Image.Resampling.LANCZOS)
            buffer = io.BytesIO()
            resized.save(buffer, format="JPEG", quality=85, optimize=True)
            out = buffer.getvalue()
            logger.debug(
                "OCR 缩边 {}x{} -> {}x{} ({} -> {} bytes)",
                width,
                height,
                new_size[0],
                new_size[1],
                len(image_data),
                len(out),
            )
            return out
    except Exception as exc:  # noqa: BLE001
        logger.debug("OCR 缩边失败，使用原图: {}", exc)
        return image_data
