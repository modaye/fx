"""oar-ocr-json 多 worker 进程池。

每个 worker 是独立的常驻子进程；借出 → 识别 → 归还，供多线程并发调用。
另支持单进程批量协议（``images_base64``），避免多进程 CPU 超卖。
"""

from __future__ import annotations

import time
from base64 import b64encode
from queue import Empty, Queue
from threading import Lock
from typing import Any, Sequence

from loguru import logger

from layer.ocr.ppocr_api import GetOcrApi

__all__ = ["OarWorkerPool"]


class OarWorkerPool:
    """固定数量的 oar-ocr-json 子进程池。"""

    def __init__(
        self,
        *,
        exe_path: str,
        model_size: str,
        worker_count: int,
        extra_args: Sequence[str] | None = None,
    ) -> None:
        if worker_count < 1:
            raise ValueError("worker_count 至少为 1")
        self._model_size = model_size
        self._worker_count = worker_count
        self._extra_args = [str(item) for item in (extra_args or ())]
        self._queue: Queue[Any] = Queue()
        self._engines: list[Any] = []
        self._closed = False
        self._lock = Lock()
        cli = [model_size, *self._extra_args]
        for index in range(worker_count):
            logger.info(
                "启动 oar-ocr-json worker {}/{} ({}) args={}",
                index + 1,
                worker_count,
                model_size,
                cli,
            )
            started = time.perf_counter()
            engine = GetOcrApi(str(exe_path), extraArgs=cli)
            logger.info(
                "oar-ocr-json worker {}/{} 就绪，耗时 {:.1f}s",
                index + 1,
                worker_count,
                time.perf_counter() - started,
            )
            self._engines.append(engine)
            self._queue.put(engine)

    @property
    def worker_count(self) -> int:
        return self._worker_count

    @property
    def model_size(self) -> str:
        return self._model_size

    @property
    def extra_args(self) -> tuple[str, ...]:
        return tuple(self._extra_args)

    def run_bytes(self, image_data: bytes) -> dict:
        """用池中任一空闲 worker 识别图片字节，返回管道原始 JSON 字典。"""
        return self._run(lambda engine: engine.runBytes(image_data))

    def run_base64(self, image_data: str) -> dict:
        """用池中任一空闲 worker 识别 base64 图片。"""
        return self._run(lambda engine: engine.runBase64(image_data))

    def run_batch_bytes(self, images: Sequence[bytes]) -> list[dict]:
        """
        单次请求批量识别（走 ``images_base64`` 协议）。

        Returns:
            与入参等长的原始响应片段列表；每项为 ``{"code", "data"}`` 形状的伪单图结果，
            便于复用 ``_rows_from_pipe_data``。
        """
        if not images:
            return []
        payloads = [b64encode(item).decode("ascii") for item in images]

        def _action(engine: Any) -> dict:
            return engine.runDict({"images_base64": payloads})

        raw = self._run(_action)
        return _expand_batch_response(raw, len(images))

    def close(self) -> None:
        """关闭全部子进程。可重复调用。"""
        with self._lock:
            if self._closed:
                return
            self._closed = True
            engines = list(self._engines)
            self._engines.clear()
        for engine in engines:
            try:
                engine.exit()
            except Exception as exc:  # noqa: BLE001
                logger.debug("关闭 oar worker 时忽略: {}", exc)
        while True:
            try:
                self._queue.get_nowait()
            except Empty:
                break

    def _run(self, action) -> dict:  # noqa: ANN001
        if self._closed:
            raise RuntimeError("OCR worker 池已关闭")
        engine = self._queue.get()
        try:
            result = action(engine)
            return result if isinstance(result, dict) else {}
        finally:
            if not self._closed:
                self._queue.put(engine)


def _expand_batch_response(raw: dict, expected: int) -> list[dict]:
    """把批量 ``data: [[rows], ...]`` 拆成伪单图响应列表。"""
    code = raw.get("code")
    data = raw.get("data")
    if code != 100 or not isinstance(data, list):
        # 整批失败时每张都返回同一错误壳，避免调用方长度错位
        fallback = raw if isinstance(raw, dict) else {"code": 900, "data": "batch failed"}
        return [fallback for _ in range(expected)]
    out: list[dict] = []
    for item in data:
        if isinstance(item, list):
            out.append({"code": 100 if item else 101, "data": item if item else "图片中未识别出文字。"})
        elif isinstance(item, dict):
            out.append(item)
        else:
            out.append({"code": 101, "data": "图片中未识别出文字。"})
    while len(out) < expected:
        out.append({"code": 101, "data": "图片中未识别出文字。"})
    return out[:expected]
