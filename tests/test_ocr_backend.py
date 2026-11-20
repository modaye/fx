"""OCR 后端选择与 RapidOCR 结果转换。不加载模型。"""

from __future__ import annotations

from types import SimpleNamespace

import pytest

from layer.ocr import engine as ocr_engine
from layer.ocr.engine import (
    DEFAULT_OCR_BACKEND,
    DEFAULT_OAR_SIZE,
    configure_ocr,
    effective_oar_size,
    effective_ocr_backend,
    selected_oar_size,
    selected_ocr_backend,
)
from layer.ocr.rapid_engine import rows_from_rapid_result


@pytest.fixture(autouse=True)
def _reset_ocr_runtime(monkeypatch: pytest.MonkeyPatch) -> None:
    """每个用例隔离运行时配置与环境变量，避免互相污染。"""
    monkeypatch.delenv(ocr_engine.OCR_BACKEND_ENV, raising=False)
    monkeypatch.delenv(ocr_engine.OAR_SIZE_ENV, raising=False)
    ocr_engine._runtime_backend = None
    ocr_engine._runtime_oar_size = None
    yield
    ocr_engine._runtime_backend = None
    ocr_engine._runtime_oar_size = None


def test_defaults_are_oar_tiny() -> None:
    assert DEFAULT_OCR_BACKEND == "oar"
    assert DEFAULT_OAR_SIZE == "tiny"
    assert selected_ocr_backend(None) == "oar"
    assert selected_oar_size(None) == "tiny"
    assert effective_ocr_backend() == "oar"
    assert effective_oar_size() == "tiny"


def test_backend_unknown_falls_back_to_default() -> None:
    assert selected_ocr_backend("") == "oar"
    assert selected_ocr_backend("unknown") == "oar"


def test_backend_accepts_rapidocr_aliases() -> None:
    assert selected_ocr_backend("rapidocr") == "rapidocr"
    assert selected_ocr_backend("Rapid") == "rapidocr"


def test_backend_accepts_explicit_paddle() -> None:
    assert selected_ocr_backend("paddle") == "paddle"
    assert selected_ocr_backend("Paddle") == "paddle"


def test_backend_accepts_oar_aliases() -> None:
    assert selected_ocr_backend("oar") == "oar"
    assert selected_ocr_backend("oarocr") == "oar"
    assert selected_ocr_backend("OAR-OCR") == "oar"


def test_oar_size_aliases_and_invalid() -> None:
    assert selected_oar_size("tiny") == "tiny"
    assert selected_oar_size("MEDIUM") == "medium"
    assert selected_oar_size("huge") == "tiny"


def test_configure_ocr_sets_runtime_until_env_overrides(monkeypatch: pytest.MonkeyPatch) -> None:
    configure_ocr(backend="oar", oar_size="medium")
    assert effective_ocr_backend() == "oar"
    assert effective_oar_size() == "medium"
    monkeypatch.setenv(ocr_engine.OAR_SIZE_ENV, "small")
    assert effective_oar_size() == "small"
    monkeypatch.setenv(ocr_engine.OCR_BACKEND_ENV, "paddle")
    assert effective_ocr_backend() == "paddle"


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
