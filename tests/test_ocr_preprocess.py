"""证件 OCR 缩边前处理。"""

from __future__ import annotations

import io

from PIL import Image

from layer.ocr.preprocess import prepare_ocr_image_bytes


def _png_bytes(width: int, height: int) -> bytes:
    image = Image.new("RGB", (width, height), color=(240, 240, 240))
    buffer = io.BytesIO()
    image.save(buffer, format="PNG")
    return buffer.getvalue()


def test_prepare_skips_when_within_limit() -> None:
    raw = _png_bytes(800, 600)
    assert prepare_ocr_image_bytes(raw, max_side=1600) is raw


def test_prepare_downscales_large_image() -> None:
    raw = _png_bytes(4000, 3000)
    out = prepare_ocr_image_bytes(raw, max_side=1600)
    assert out is not raw
    assert len(out) < len(raw)
    with Image.open(io.BytesIO(out)) as image:
        assert image.format == "JPEG"
        assert max(image.size) == 1600
        assert image.size[0] == 1600
        assert image.size[1] == 1200


def test_prepare_disabled_when_max_side_zero() -> None:
    raw = _png_bytes(4000, 3000)
    assert prepare_ocr_image_bytes(raw, max_side=0) is raw
