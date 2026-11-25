"""oar worker 池：常驻复用，不按张冷启动。"""

from __future__ import annotations

from types import SimpleNamespace

import pytest

from layer.ocr import engine as ocr_engine
from layer.ocr.pool import OarWorkerPool


@pytest.fixture(autouse=True)
def _reset_ocr(monkeypatch: pytest.MonkeyPatch) -> None:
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


class _FakeEngine:
    """模拟管道 OCR：记录构造次数与调用次数。"""

    created = 0

    def __init__(self, *_args, **_kwargs) -> None:
        type(self).created += 1
        self.calls = 0
        self.batch_calls = 0
        self.exited = False

    def runBytes(self, data: bytes) -> dict:
        self.calls += 1
        return {
            "code": 100,
            "data": [
                {
                    "text": f"ok-{len(data)}",
                    "score": 0.99,
                    "box": [[0, 0], [1, 0], [1, 1], [0, 1]],
                }
            ],
        }

    def runBase64(self, data: str) -> dict:
        return self.runBytes(data.encode("utf-8"))

    def runDict(self, payload: dict) -> dict:
        if "images_base64" in payload:
            self.batch_calls += 1
            rows = []
            for item in payload["images_base64"]:
                rows.append(
                    [
                        {
                            "text": f"ok-{len(item)}",
                            "score": 0.99,
                            "box": [[0, 0], [1, 0], [1, 1], [0, 1]],
                        }
                    ]
                )
            return {"code": 100, "data": rows}
        return {"code": 900, "data": "unexpected"}

    def exit(self) -> None:
        self.exited = True


def test_pool_starts_workers_once_and_reuses(monkeypatch: pytest.MonkeyPatch) -> None:
    _FakeEngine.created = 0
    monkeypatch.setattr("layer.ocr.pool.GetOcrApi", _FakeEngine)

    pool = OarWorkerPool(exe_path="fake.exe", model_size="small", worker_count=2)
    assert _FakeEngine.created == 2

    for _ in range(5):
        result = pool.run_bytes(b"abc")
        assert result["data"][0]["score"] == 0.99

    # 连续识别不应再构造引擎
    assert _FakeEngine.created == 2
    engines = list(pool._engines)
    pool.close()
    assert all(engine.exited for engine in engines)
    assert pool._engines == []


def test_ocr_image_reuses_pool_across_calls(monkeypatch: pytest.MonkeyPatch) -> None:
    _FakeEngine.created = 0
    monkeypatch.setattr("layer.ocr.pool.GetOcrApi", _FakeEngine)
    monkeypatch.setattr(ocr_engine, "resolve_oarocr_exe", lambda: "fake.exe")
    ocr_engine.configure_ocr(backend="oar", oar_size="small", workers=2)

    for _ in range(6):
        rows = ocr_engine.ocr_image(b"payload")
        assert rows and rows[0]["text"].startswith("ok-")

    assert _FakeEngine.created == 2
    assert ocr_engine.get_oar_pool().worker_count == 2


def test_selected_ocr_workers_and_env(monkeypatch: pytest.MonkeyPatch) -> None:
    assert ocr_engine.selected_ocr_workers("4") == 4
    assert ocr_engine.selected_ocr_workers("0") == 1
    assert ocr_engine.selected_ocr_workers("bad") >= 1
    ocr_engine.configure_ocr(dispatch="pool")
    monkeypatch.setenv(ocr_engine.OCR_WORKERS_ENV, "3")
    assert ocr_engine.effective_ocr_workers() == 3


def test_batch_dispatch_uses_single_request(monkeypatch: pytest.MonkeyPatch) -> None:
    _FakeEngine.created = 0
    monkeypatch.setattr("layer.ocr.pool.GetOcrApi", _FakeEngine)
    monkeypatch.setattr(ocr_engine, "resolve_oarocr_exe", lambda: "fake.exe")
    ocr_engine.configure_ocr(
        backend="oar",
        oar_size="small",
        dispatch="batch",
        workers=1,
        intra_threads=4,
        image_batch=8,
    )
    rows = ocr_engine.ocr_many([b"a", b"bb", b"ccc"])
    assert len(rows) == 3
    assert all(item and item[0]["score"] == 0.99 for item in rows)
    assert _FakeEngine.created == 1
    engine = ocr_engine.get_oar_pool()._engines[0]
    assert engine.batch_calls == 1
