"""OCR 引擎入口：默认 oar-ocr-json（PP-OCRv6 tiny），可切换尺寸或其它后端。

各后端均返回 ``{"box", "score", "text"}``。证件扫描、信息提取和双层 PDF
只依赖这个形状，因此换引擎不必改调用方。

``LAYER_OCR_BACKEND``：

- 未设置：使用运行时配置，再回落到默认 ``oar``；
- ``oar`` / ``oarocr``：oar-ocr-json 常驻子进程（协议同 PaddleOCR-json）；
- ``paddle``：PaddleOCR-json 1.4.1（PP-OCRv3）；
- ``rapidocr`` / ``rapid``：进程内 RapidOCR（PP-OCRv6 medium）。

``LAYER_OAROCR_SIZE``：``tiny`` / ``small`` / ``medium``（默认 ``tiny``）。

环境变量优先于 :func:`configure_ocr` 的运行时配置。RapidOCR 失败时退回 PaddleOCR-json。
"""

from __future__ import annotations

import os
from threading import RLock

from loguru import logger

from layer.ocr.ppocr_api import GetOcrApi
from layer.paths import resolve_oarocr_exe, resolve_paddleocr_exe

_ocr_engine = None
_oar_engine = None
_oar_engine_size: str | None = None
_runtime_backend: str | None = None
_runtime_oar_size: str | None = None
lock = RLock()

OCR_BACKEND_ENV = "LAYER_OCR_BACKEND"
"""选择 OCR 后端的环境变量名。"""

OAR_SIZE_ENV = "LAYER_OAROCR_SIZE"
"""oar-ocr-json 模型尺寸：tiny / small / medium。"""

DEFAULT_OCR_BACKEND = "oar"
"""未设置环境变量且未调用 configure 时使用的后端。"""

DEFAULT_OAR_SIZE = "tiny"
"""oar-ocr-json 默认模型尺寸。"""

OAR_SIZES = ("tiny", "small", "medium")
"""可选的 oar 模型尺寸。"""


def selected_ocr_backend(env_value: str | None = None) -> str:
    """
    将原始字符串规范为后端名。

    Returns:
        ``"rapidocr"``、``"paddle"`` 或 ``"oar"``。空值和无法识别的值按默认后端处理。
    """
    raw = DEFAULT_OCR_BACKEND if env_value is None else env_value
    token = raw.strip().lower()
    if not token:
        return DEFAULT_OCR_BACKEND
    if token == "paddle":
        return "paddle"
    if token in {"oar", "oarocr", "oar-ocr"}:
        return "oar"
    if token in {"rapid", "rapidocr"}:
        return "rapidocr"
    return DEFAULT_OCR_BACKEND


def selected_oar_size(env_value: str | None = None) -> str:
    """解析 oar-ocr-json 模型尺寸，非法值回退到默认 tiny。"""
    raw = DEFAULT_OAR_SIZE if env_value is None else env_value
    token = raw.strip().lower()
    if token in OAR_SIZES:
        return token
    return DEFAULT_OAR_SIZE


def configure_ocr(*, backend: str | None = None, oar_size: str | None = None) -> None:
    """
    设置进程内 OCR 偏好（供 UI / 启动流程调用）。

    若已启动的 oar 子进程尺寸与新配置不一致，会关闭旧进程，下次识别再拉起。
    环境变量仍优先于本配置。
    """
    global _runtime_backend, _runtime_oar_size
    with lock:
        if backend is not None:
            _runtime_backend = selected_ocr_backend(backend)
        if oar_size is not None:
            new_size = selected_oar_size(oar_size)
            if _runtime_oar_size != new_size:
                _runtime_oar_size = new_size
                _shutdown_oar_unlocked()
        logger.info(
            "OCR 运行时配置: backend={} oar_size={}",
            effective_ocr_backend_unlocked(),
            effective_oar_size_unlocked(),
        )


def reset_ocr_engines() -> None:
    """关闭已启动的管道 OCR 子进程（下次识别再惰性启动）。"""
    with lock:
        _shutdown_paddle_unlocked()
        _shutdown_oar_unlocked()


def effective_ocr_backend() -> str:
    """当前实际后端：环境变量 > 运行时配置 > 默认。"""
    with lock:
        return effective_ocr_backend_unlocked()


def effective_oar_size() -> str:
    """当前实际 oar 尺寸：环境变量 > 运行时配置 > 默认。"""
    with lock:
        return effective_oar_size_unlocked()


def effective_ocr_backend_unlocked() -> str:
    env = os.environ.get(OCR_BACKEND_ENV)
    if env is not None and str(env).strip():
        return selected_ocr_backend(env)
    if _runtime_backend is not None:
        return selected_ocr_backend(_runtime_backend)
    return DEFAULT_OCR_BACKEND


def effective_oar_size_unlocked() -> str:
    env = os.environ.get(OAR_SIZE_ENV)
    if env is not None and str(env).strip():
        return selected_oar_size(env)
    if _runtime_oar_size is not None:
        return selected_oar_size(_runtime_oar_size)
    return DEFAULT_OAR_SIZE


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


def get_oar_engine():
    """
    延迟初始化 oar-ocr-json 引擎（协议与 PaddleOCR-json 相同）。

    尺寸来自 :func:`effective_oar_size`；尺寸变更后会重建子进程。
    """
    global _oar_engine, _oar_engine_size
    size = effective_oar_size_unlocked()
    if _oar_engine is not None and _oar_engine_size != size:
        _shutdown_oar_unlocked()
    if _oar_engine is None:
        path = resolve_oarocr_exe()
        logger.info("正在启动 oar-ocr-json: {} ({})", path, size)
        _oar_engine = GetOcrApi(str(path), extraArgs=[size])
        _oar_engine_size = size
    return _oar_engine


def ocr_image(image_data: str | bytes) -> list[dict]:
    """
    对图片进行 OCR。

    Args:
        image_data: Base64 编码字符串或原始字节。

    Returns:
        OCR 结果列表，每项包含 ``box``、``score``、``text``。
    """
    backend = effective_ocr_backend()
    if backend == "rapidocr":
        try:
            return _recognize_rapid(image_data)
        except Exception as exc:
            logger.warning("RapidOCR 不可用，改用 PaddleOCR-json: {}", exc)
            return _recognize_pipe(image_data, get_ocr_engine)
    if backend == "oar":
        return _recognize_pipe(image_data, get_oar_engine)
    return _recognize_pipe(image_data, get_ocr_engine)


def _recognize_rapid(image_data: str | bytes) -> list[dict]:
    """调用 RapidOCR。导入放在函数内，未识别时不加载 ONNX。"""
    from layer.ocr.rapid_engine import recognize_rapid

    return recognize_rapid(image_data)


def _recognize_pipe(image_data: str | bytes, engine_factory) -> list[dict]:
    """调用管道协议 OCR（PaddleOCR-json / oar-ocr-json）。"""
    try:
        with lock:
            engine = engine_factory()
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


def _shutdown_paddle_unlocked() -> None:
    global _ocr_engine
    if _ocr_engine is None:
        return
    try:
        _ocr_engine.exit()
    except Exception as exc:
        logger.debug("关闭 PaddleOCR-json 时忽略: {}", exc)
    _ocr_engine = None


def _shutdown_oar_unlocked() -> None:
    global _oar_engine, _oar_engine_size
    if _oar_engine is None:
        return
    try:
        _oar_engine.exit()
    except Exception as exc:
        logger.debug("关闭 oar-ocr-json 时忽略: {}", exc)
    _oar_engine = None
    _oar_engine_size = None


__all__ = [
    "DEFAULT_OCR_BACKEND",
    "DEFAULT_OAR_SIZE",
    "OCR_BACKEND_ENV",
    "OAR_SIZE_ENV",
    "OAR_SIZES",
    "configure_ocr",
    "effective_oar_size",
    "effective_ocr_backend",
    "get_oar_engine",
    "get_ocr_engine",
    "lock",
    "ocr_image",
    "reset_ocr_engines",
    "selected_oar_size",
    "selected_ocr_backend",
]
