"""OCR 后端选择与 RapidOCR 结果转换。不加载模型。"""

from __future__ import annotations

from types import SimpleNamespace

from layer.ocr.engine import selected_ocr_backend
from layer.ocr.rapid_engine import rows_from_rapid_result


def test_backend_defaults_to_rapidocr() -> None:
    assert selected_ocr_backend(None) == "rapidocr"
    assert selected_ocr_backend("") == "rapidocr"
    assert selected_ocr_backend("unknown") == "rapidocr"


def test_backend_accepts_rapidocr_aliases() -> None:
    assert selected_ocr_backend("rapidocr") == "rapidocr"
    assert selected_ocr_backend("Rapid") == "rapidocr"


def test_backend_accepts_explicit_paddle() -> None:
    assert selected_ocr_backend("paddle") == "paddle"
    assert selected_ocr_backend("Paddle") == "paddle"


def test_rapid_rows_keep_paddle_shape() -> None:
    result = SimpleNamespace(
        boxes=[[[1, 2], [30, 2], [30, 20], [1, 20]]],
        txts=("姓名：张三",),
        scores=(0.91,),
    )
    rows = rows_from_rapid_result(result)
    assert rows == [
        {
            "box": [[1.0, 2.0], [30.0, 2.0], [30.0, 20.0], [1.0, 20.0]],
            "score": 0.91,
            "text": "姓名：张三",
        }
    ]


def test_rapid_rows_empty_when_nothing_recognized() -> None:
    assert rows_from_rapid_result(SimpleNamespace(boxes=None, txts=None, scores=None)) == []
    assert rows_from_rapid_result(SimpleNamespace()) == []
