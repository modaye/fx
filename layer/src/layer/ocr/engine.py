"""OCR 引擎入口：oar-ocr-json（PP-OCRv6），可切换尺寸与调度。

识别结果为 ``{"box", "score", "text"}``。证件扫描、信息提取和双层 PDF
只依赖这个形状。

运行时只启动 oar-ocr-json。``LAYER_OCR_BACKEND`` 的取值会被忽略。

``LAYER_OAROCR_SIZE``：``tiny`` / ``small`` / ``medium``（默认 ``small``）。

``LAYER_OCR_WORKERS``：oar 进程池 worker 数（``dispatch=pool`` 时生效）。

``LAYER_OCR_DISPATCH``：``batch``（默认，单进程批 predict）或 ``pool``（多子进程）。

``LAYER_OAR_INTRA_THREADS`` / ``LAYER_OAR_IMAGE_BATCH``：可选；默认不传，
由 oar/ORT 自行决定（实测强制批大小无明显收益）。

``LAYER_OAR_DEVICE``：``auto``（默认，Windows 探测 DirectML，失败回退 CPU）/
``cpu`` / ``directml``。不要求用户安装 CUDA。

``LAYER_OCR_MAX_SIDE``：送入 OCR 前最长边像素（默认 1600；``0`` 关闭）。
证件手机原图缩边通常比多 worker 更有效。

环境变量优先于 :func:`configure_ocr` 的运行时配置。
"""

from __future__ import annotations

import os
import time
from collections.abc import Sequence
from concurrent.futures import ThreadPoolExecutor
from threading import RLock

from loguru import logger

from layer.ocr.pool import OarWorkerPool
from layer.ocr.preprocess import DEFAULT_OCR_MAX_SIDE, prepare_ocr_image_bytes
from layer.paths import resolve_oarocr_exe

_oar_pool: OarWorkerPool | None = None
_runtime_backend: str | None = None
_runtime_oar_size: str | None = None
_runtime_workers: int | None = None
_runtime_dispatch: str | None = None
_runtime_intra_threads: int | None = None
_runtime_image_batch: int | None = None
_runtime_device: str | None = None
_runtime_max_side: int | None = None
lock = RLock()

OCR_BACKEND_ENV = "LAYER_OCR_BACKEND"
"""选择 OCR 后端的环境变量名。"""

OAR_SIZE_ENV = "LAYER_OAROCR_SIZE"
"""oar-ocr-json 模型尺寸：tiny / small / medium。"""

OCR_WORKERS_ENV = "LAYER_OCR_WORKERS"
"""oar 并发 worker 数量。"""

OCR_DISPATCH_ENV = "LAYER_OCR_DISPATCH"
"""``batch`` 或 ``pool``。"""

OAR_INTRA_THREADS_ENV = "LAYER_OAR_INTRA_THREADS"
"""oar-ocr-json ``--intra-threads``。"""

OAR_IMAGE_BATCH_ENV = "LAYER_OAR_IMAGE_BATCH"
"""oar-ocr-json ``--image-batch``，同时作为 Python 侧分块大小。"""

OAR_DEVICE_ENV = "LAYER_OAR_DEVICE"
"""``auto`` / ``cpu`` / ``directml``。"""

OCR_MAX_SIDE_ENV = "LAYER_OCR_MAX_SIDE"
"""OCR 前最长边限制。"""

DEFAULT_OCR_BACKEND = "oar"
"""未设置环境变量且未调用 configure 时使用的后端。"""

DEFAULT_OAR_SIZE = "small"
"""oar-ocr-json 默认模型尺寸（均衡：准确率优先于极速）。"""

DEFAULT_OCR_DISPATCH = "batch"
"""默认走单进程批处理，避免多进程 ORT 超卖。"""

DEFAULT_OAR_IMAGE_BATCH = 1
"""未显式配置时的 Python 侧分块大小（1 = 逐张，不强制 oar --image-batch）。"""

DEFAULT_OAR_DEVICE = "auto"
"""默认自动探测 GPU（DirectML），不可用则 CPU。"""

OAR_SIZES = ("tiny", "small", "medium")
"""可选的 oar 模型尺寸。"""

OCR_DISPATCHES = ("batch", "pool")
"""可选调度策略。"""

OAR_DEVICES = ("auto", "cpu", "directml")
"""可选推理设备。"""

DEFAULT_MAX_OCR_WORKERS = 4
"""默认并发上限，避免一次拉起过多子进程占满内存。"""


def selected_ocr_backend(env_value: str | None = None) -> str:
    """
    将原始字符串规范为后端名。

    参数保留给旧调用方，返回值固定为 oar-ocr-json。

    Returns:
        始终为 ``"oar"``。
    """
    _ = env_value
    return DEFAULT_OCR_BACKEND


def selected_oar_size(env_value: str | None = None) -> str:
    """解析 oar-ocr-json 模型尺寸，非法值回退到默认 small。"""
    raw = DEFAULT_OAR_SIZE if env_value is None else env_value
    token = raw.strip().lower()
    if token in OAR_SIZES:
        return token
    return DEFAULT_OAR_SIZE


def selected_ocr_workers(env_value: str | None = None) -> int:
    """解析 worker 数量；非法或过小回退到默认。"""
    if env_value is None:
        return _default_worker_count()
    token = str(env_value).strip()
    if not token:
        return _default_worker_count()
    try:
        value = int(token)
    except ValueError:
        return _default_worker_count()
    return max(1, min(value, 16))


def _default_worker_count() -> int:
    cpu = os.cpu_count() or 2
    return max(1, min(DEFAULT_MAX_OCR_WORKERS, cpu))


def selected_ocr_dispatch(env_value: str | None = None) -> str:
    """解析调度策略；非法值回退到默认 batch。"""
    raw = DEFAULT_OCR_DISPATCH if env_value is None else env_value
    token = str(raw).strip().lower()
    if token in OCR_DISPATCHES:
        return token
    return DEFAULT_OCR_DISPATCH


def selected_positive_int(env_value: str | None, *, default: int | None) -> int | None:
    """解析正整数；空串返回 default；非法返回 default。"""
    if env_value is None:
        return default
    token = str(env_value).strip()
    if not token:
        return default
    try:
        value = int(token)
    except ValueError:
        return default
    return value if value >= 1 else default


def selected_oar_device(env_value: str | None = None) -> str:
    """解析推理设备；非法值回退 auto。"""
    raw = DEFAULT_OAR_DEVICE if env_value is None else env_value
    token = str(raw).strip().lower()
    if token in {"dml", "directml:0", "dml:0"}:
        return "directml"
    if token in OAR_DEVICES:
        return token
    return DEFAULT_OAR_DEVICE


def configure_ocr(
    *,
    backend: str | None = None,
    oar_size: str | None = None,
    workers: int | None = None,
    dispatch: str | None = None,
    intra_threads: int | None = None,
    image_batch: int | None = None,
    device: str | None = None,
    max_side: int | None = None,
) -> None:
    """
    设置进程内 OCR 偏好（供 UI / 启动流程调用）。

    若已启动的 oar 池与配置不一致，会关闭旧池，下次识别再拉起。
    环境变量仍优先于本配置。
    """
    global _runtime_backend, _runtime_oar_size, _runtime_workers
    global _runtime_dispatch, _runtime_intra_threads, _runtime_image_batch
    global _runtime_device, _runtime_max_side
    with lock:
        if backend is not None:
            _runtime_backend = selected_ocr_backend(backend)
        if oar_size is not None:
            _runtime_oar_size = selected_oar_size(oar_size)
        if workers is not None:
            _runtime_workers = max(1, min(int(workers), 16))
        if dispatch is not None:
            _runtime_dispatch = selected_ocr_dispatch(dispatch)
        if intra_threads is not None:
            _runtime_intra_threads = max(1, int(intra_threads))
        if image_batch is not None:
            _runtime_image_batch = max(1, int(image_batch))
        if device is not None:
            _runtime_device = selected_oar_device(device)
        if max_side is not None:
            _runtime_max_side = max(0, int(max_side))
        if any(
            value is not None
            for value in (
                oar_size,
                workers,
                dispatch,
                intra_threads,
                image_batch,
                device,
            )
        ):
            _shutdown_oar_unlocked()
        logger.info(
            "OCR 运行时配置: backend={} oar_size={} workers={} dispatch={} "
            "intra_threads={} image_batch={} device={} max_side={}",
            effective_ocr_backend_unlocked(),
            effective_oar_size_unlocked(),
            effective_ocr_workers_unlocked(),
            effective_ocr_dispatch_unlocked(),
            effective_oar_intra_threads_unlocked(),
            effective_oar_image_batch_unlocked(),
            effective_oar_device_unlocked(),
            effective_ocr_max_side_unlocked(),
        )


def reset_ocr_engines() -> None:
    """关闭已启动的 oar 子进程（下次识别再惰性启动）。"""
    with lock:
        _shutdown_oar_unlocked()


def warm_ocr_engine(*, dummy_infer: bool = True) -> float:
    """
    预热 OCR：拉起 oar 子进程，并可选跑一张极小图完成 DirectML 首次编译。

    在应用启动后后台调用，避免用户第一次点「扫描」时干等十多秒。

    Returns:
        预热耗时（秒）。
    """
    started = time.perf_counter()
    with lock:
        get_oar_pool()
    if dummy_infer:
        try:
            import io

            from PIL import Image

            buf = io.BytesIO()
            Image.new("RGB", (64, 64), color=(255, 255, 255)).save(
                buf, format="JPEG", quality=80
            )
            ocr_image(buf.getvalue())
        except Exception as exc:  # noqa: BLE001
            logger.debug("OCR 预热推理忽略: {}", exc)
    elapsed = time.perf_counter() - started
    logger.info("OCR 引擎预热完成，耗时 {:.1f}s", elapsed)
    return elapsed


def effective_ocr_backend() -> str:
    """当前实际后端：环境变量 > 运行时配置 > 默认。"""
    with lock:
        return effective_ocr_backend_unlocked()


def effective_oar_size() -> str:
    """当前实际 oar 尺寸：环境变量 > 运行时配置 > 默认。"""
    with lock:
        return effective_oar_size_unlocked()


def effective_ocr_workers() -> int:
    """当前 oar 并发 worker 数：环境变量 > 运行时配置 > 默认。"""
    with lock:
        return effective_ocr_workers_unlocked()


def effective_ocr_dispatch() -> str:
    """当前调度策略：环境变量 > 运行时配置 > 默认 batch。"""
    with lock:
        return effective_ocr_dispatch_unlocked()


def effective_oar_intra_threads() -> int | None:
    """oar ORT intra 线程；``None`` 表示不传参，用库默认。"""
    with lock:
        return effective_oar_intra_threads_unlocked()


def effective_oar_image_batch() -> int:
    """Python 侧分块大小；未配置时为 1（逐张）。"""
    with lock:
        value = effective_oar_image_batch_unlocked()
        return value if value is not None else DEFAULT_OAR_IMAGE_BATCH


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


def effective_ocr_workers_unlocked() -> int:
    if effective_ocr_dispatch_unlocked() == "batch":
        # 批处理只需要一个常驻进程；多 worker 在该模式下无收益且浪费内存
        env = os.environ.get(OCR_WORKERS_ENV)
        if env is not None and str(env).strip():
            return selected_ocr_workers(env)
        if _runtime_workers is not None:
            return max(1, min(_runtime_workers, 16))
        return 1
    env = os.environ.get(OCR_WORKERS_ENV)
    if env is not None and str(env).strip():
        return selected_ocr_workers(env)
    if _runtime_workers is not None:
        return max(1, min(_runtime_workers, 16))
    return _default_worker_count()


def effective_ocr_dispatch_unlocked() -> str:
    env = os.environ.get(OCR_DISPATCH_ENV)
    if env is not None and str(env).strip():
        return selected_ocr_dispatch(env)
    if _runtime_dispatch is not None:
        return selected_ocr_dispatch(_runtime_dispatch)
    return DEFAULT_OCR_DISPATCH


def effective_oar_intra_threads_unlocked() -> int | None:
    """仅在显式配置时传 ``--intra-threads``；默认不传，交给 ORT/设备自行决定。"""
    env = os.environ.get(OAR_INTRA_THREADS_ENV)
    if env is not None and str(env).strip():
        return selected_positive_int(env, default=None)
    if _runtime_intra_threads is not None:
        return _runtime_intra_threads
    return None


def effective_oar_image_batch_unlocked() -> int | None:
    """显式配置的 ``--image-batch``；``None`` 表示不向 oar 传该参数。"""
    env = os.environ.get(OAR_IMAGE_BATCH_ENV)
    if env is not None and str(env).strip():
        return selected_positive_int(env, default=None)
    if _runtime_image_batch is not None:
        return _runtime_image_batch
    return None


def effective_oar_device() -> str:
    """当前推理设备：环境变量 > 运行时 > 默认 auto。"""
    with lock:
        return effective_oar_device_unlocked()


def effective_ocr_max_side() -> int:
    """OCR 前最长边限制；``0`` 表示不缩放。"""
    with lock:
        return effective_ocr_max_side_unlocked()


def effective_oar_device_unlocked() -> str:
    env = os.environ.get(OAR_DEVICE_ENV)
    if env is not None and str(env).strip():
        return selected_oar_device(env)
    if _runtime_device is not None:
        return selected_oar_device(_runtime_device)
    return DEFAULT_OAR_DEVICE


def effective_ocr_max_side_unlocked() -> int:
    env = os.environ.get(OCR_MAX_SIDE_ENV)
    if env is not None and str(env).strip():
        value = selected_positive_int(env, default=None)
        if value is None:
            # 允许显式 0 关闭缩边
            token = str(env).strip()
            if token == "0":
                return 0
            return DEFAULT_OCR_MAX_SIDE
        return value
    if _runtime_max_side is not None:
        return max(0, _runtime_max_side)
    return DEFAULT_OCR_MAX_SIDE


def _oar_cli_extra_args_unlocked() -> list[str]:
    """组装传给 oar-ocr-json 的可选 CLI 参数。"""
    args: list[str] = ["--device", effective_oar_device_unlocked()]
    intra = effective_oar_intra_threads_unlocked()
    if intra is not None:
        args.extend(["--intra-threads", str(intra)])
    image_batch = effective_oar_image_batch_unlocked()
    if image_batch is not None:
        args.extend(["--image-batch", str(max(1, image_batch))])
    return args


def get_oar_pool() -> OarWorkerPool:
    """
    延迟初始化 oar-ocr-json worker 池。

    尺寸、worker 数与 CLI 调优参数变更后会重建池。
    """
    global _oar_pool
    size = effective_oar_size_unlocked()
    workers = effective_ocr_workers_unlocked()
    extra = tuple(_oar_cli_extra_args_unlocked())
    if _oar_pool is not None and (
        _oar_pool.model_size != size
        or _oar_pool.worker_count != workers
        or _oar_pool.extra_args != extra
    ):
        _shutdown_oar_unlocked()
    if _oar_pool is None:
        path = resolve_oarocr_exe()
        logger.info(
            "正在启动 oar-ocr-json 池: {} (size={} workers={} dispatch={} extra={})",
            path,
            size,
            workers,
            effective_ocr_dispatch_unlocked(),
            list(extra),
        )
        _oar_pool = OarWorkerPool(
            exe_path=str(path),
            model_size=size,
            worker_count=workers,
            extra_args=extra,
        )
    return _oar_pool


def get_oar_engine():
    """
    兼容旧调用：返回池中的「逻辑引擎」不可再直接拿到单个子进程。

    新代码请用 :func:`ocr_image` / :func:`ocr_many`。此处返回池对象本身，
    仅供仍调用 ``get_oar_engine().runBytes`` 的旧路径；池没有这些方法时会失败，
    因此推荐改走 :func:`ocr_image`。
    """
    return get_oar_pool()


def ocr_image(image_data: str | bytes) -> list[dict]:
    """
    对图片进行 OCR。

    Args:
        image_data: Base64 编码字符串或原始字节。

    Returns:
        OCR 结果列表，每项包含 ``box``、``score``、``text``。
    """
    prepared = _prepare_ocr_payload(image_data)
    return _recognize_oar(prepared)


def _prepare_ocr_payload(image_data: str | bytes) -> bytes:
    """统一转为字节并按 ``max_side`` 缩边（证件大图优化）。"""
    raw = _coerce_image_bytes(image_data)
    return prepare_ocr_image_bytes(raw, max_side=effective_ocr_max_side())


def ocr_many(
    images: Sequence[bytes | str],
    *,
    max_workers: int | None = None,
) -> list[list[dict]]:
    """
    批量识别多张图，顺序与入参一致。

    ``dispatch=batch``（默认）时走单进程 ``images_base64`` 批协议；
    ``dispatch=pool`` 时用多子进程 + 线程池分发。
    """
    if not images:
        return []
    if effective_ocr_dispatch() == "batch":
        return _ocr_many_batch(images)
    workers = max_workers if max_workers is not None else effective_ocr_workers()
    workers = max(1, min(int(workers), len(images)))
    if workers == 1 or len(images) == 1:
        return [ocr_image(item) for item in images]
    with ThreadPoolExecutor(max_workers=workers) as pool:
        return list(pool.map(ocr_image, list(images)))


def _ocr_many_batch(images: Sequence[bytes | str]) -> list[list[dict]]:
    """单 oar 进程内批量 predict，按 image_batch 分块发送。"""
    payloads = [_prepare_ocr_payload(item) for item in images]
    chunk = max(1, effective_oar_image_batch())
    out: list[list[dict]] = []
    try:
        with lock:
            pool = get_oar_pool()
        for start in range(0, len(payloads), chunk):
            part = payloads[start : start + chunk]
            raws = pool.run_batch_bytes(part)
            out.extend(_rows_from_pipe_data(raw) for raw in raws)
    except Exception as exc:
        logger.error("OCR 批量识别失败，回退逐张: {}", exc)
        return [ocr_image(item) for item in images]
    return out


def _coerce_image_bytes(image_data: bytes | str) -> bytes:
    if isinstance(image_data, bytes):
        return image_data
    # 调用方若已给 base64 字符串，按 latin-1 透传再走单图路径更安全；
    # 批协议需要原始字节，这里要求调用方优先传 bytes。
    from base64 import b64decode

    try:
        return b64decode(image_data, validate=False)
    except Exception:
        return image_data.encode("utf-8")


def map_ocr(
    ocr,
    images: Sequence[bytes],
    *,
    max_workers: int | None = None,
) -> list[list[dict]]:
    """
    对任意 ``ocr(bytes)->rows`` 回调做批量识别。

    若 ``ocr`` 就是 :func:`ocr_image`（证件扫描默认），走进程池并发；
    测试注入的假引擎仍串行，避免非线程安全实现被并行打爆。
    """
    if not images:
        return []
    if ocr is ocr_image:
        return ocr_many(images, max_workers=max_workers)
    return [ocr(item) for item in images]


def _recognize_oar(image_data: str | bytes) -> list[dict]:
    """从 oar worker 池借一个子进程识别。"""
    try:
        with lock:
            pool = get_oar_pool()
        if isinstance(image_data, bytes):
            data = pool.run_bytes(image_data)
        else:
            data = pool.run_base64(image_data)
        return _rows_from_pipe_data(data)
    except Exception as exc:
        logger.error("OCR 识别失败: {}", exc)
        return []


def _rows_from_pipe_data(data: object) -> list[dict]:
    if not isinstance(data, dict):
        return []
    rows = data.get("data", [])
    if not isinstance(rows, list):
        return []
    results: list[dict] = []
    for row in rows:
        if not isinstance(row, dict):
            continue
        text = row.get("text", "")
        score = row.get("score", 0.0)
        box = row.get("box")
        if text and score > 0.5 and box:
            results.append({"box": box, "score": score, "text": text})
    return results


def _shutdown_oar_unlocked() -> None:
    global _oar_pool
    if _oar_pool is None:
        return
    try:
        _oar_pool.close()
    except Exception as exc:
        logger.debug("关闭 oar worker 池时忽略: {}", exc)
    _oar_pool = None


__all__ = [
    "DEFAULT_MAX_OCR_WORKERS",
    "DEFAULT_OCR_BACKEND",
    "DEFAULT_OCR_DISPATCH",
    "DEFAULT_OAR_SIZE",
    "OCR_BACKEND_ENV",
    "OCR_DISPATCH_ENV",
    "OCR_WORKERS_ENV",
    "OAR_IMAGE_BATCH_ENV",
    "OAR_INTRA_THREADS_ENV",
    "OAR_SIZE_ENV",
    "OAR_SIZES",
    "configure_ocr",
    "effective_oar_image_batch",
    "effective_oar_intra_threads",
    "effective_oar_size",
    "effective_ocr_backend",
    "effective_ocr_dispatch",
    "effective_ocr_workers",
    "get_oar_engine",
    "get_oar_pool",
    "lock",
    "map_ocr",
    "ocr_image",
    "ocr_many",
    "reset_ocr_engines",
    "selected_oar_size",
    "selected_ocr_backend",
    "selected_ocr_dispatch",
    "selected_ocr_workers",
    "warm_ocr_engine",
]
