"""OCR 后端选择。不加载模型、不启动子进程。"""

from __future__ import annotations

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


@pytest.fixture(autouse=True)
def _reset_ocr_runtime(monkeypatch: pytest.MonkeyPatch) -> None:
    """每个用例隔离运行时配置与环境变量，避免互相污染。"""
    for name in (
        ocr_engine.OCR_BACKEND_ENV,
        ocr_engine.OAR_SIZE_ENV,
        ocr_engine.OCR_WORKERS_ENV,
        ocr_engine.OCR_DISPATCH_ENV,
        ocr_engine.OAR_INTRA_THREADS_ENV,
        ocr_engine.OAR_IMAGE_BATCH_ENV,
        ocr_engine.OAR_DEVICE_ENV,
        ocr_engine.OCR_MAX_SIDE_ENV,
    ):
        monkeypatch.delenv(name, raising=False)
    ocr_engine.reset_ocr_engines()
    ocr_engine._runtime_backend = None
    ocr_engine._runtime_oar_size = None
    ocr_engine._runtime_workers = None
    ocr_engine._runtime_dispatch = None
    ocr_engine._runtime_intra_threads = None
    ocr_engine._runtime_image_batch = None
    ocr_engine._runtime_device = None
    ocr_engine._runtime_max_side = None
    yield
    ocr_engine.reset_ocr_engines()
    ocr_engine._runtime_backend = None
    ocr_engine._runtime_oar_size = None
    ocr_engine._runtime_workers = None
    ocr_engine._runtime_dispatch = None
    ocr_engine._runtime_intra_threads = None
    ocr_engine._runtime_image_batch = None
    ocr_engine._runtime_device = None
    ocr_engine._runtime_max_side = None


def test_defaults_are_oar_small() -> None:
    assert DEFAULT_OCR_BACKEND == "oar"
    assert DEFAULT_OAR_SIZE == "small"
    assert selected_ocr_backend(None) == "oar"
    assert selected_oar_size(None) == "small"
    assert effective_ocr_backend() == "oar"
    assert effective_oar_size() == "small"


def test_backend_unknown_falls_back_to_default() -> None:
    assert selected_ocr_backend("") == "oar"
    assert selected_ocr_backend("unknown") == "oar"


def test_removed_backends_stay_on_oar() -> None:
    assert selected_ocr_backend("rapidocr") == "oar"
    assert selected_ocr_backend("Rapid") == "oar"
    assert selected_ocr_backend("paddle") == "oar"
    assert selected_ocr_backend("Paddle") == "oar"


def test_backend_accepts_oar_aliases() -> None:
    assert selected_ocr_backend("oar") == "oar"
    assert selected_ocr_backend("oarocr") == "oar"
    assert selected_ocr_backend("OAR-OCR") == "oar"


def test_oar_size_aliases_and_invalid() -> None:
    assert selected_oar_size("tiny") == "tiny"
    assert selected_oar_size("MEDIUM") == "medium"
    assert selected_oar_size("huge") == "small"


def test_configure_ocr_sets_runtime_until_env_overrides(monkeypatch: pytest.MonkeyPatch) -> None:
    configure_ocr(backend="oar", oar_size="medium")
    assert effective_ocr_backend() == "oar"
    assert effective_oar_size() == "medium"
    monkeypatch.setenv(ocr_engine.OAR_SIZE_ENV, "small")
    assert effective_oar_size() == "small"
    monkeypatch.setenv(ocr_engine.OCR_BACKEND_ENV, "paddle")
    assert effective_ocr_backend() == "oar"
    monkeypatch.setenv(ocr_engine.OCR_BACKEND_ENV, "rapidocr")
    assert effective_ocr_backend() == "oar"
