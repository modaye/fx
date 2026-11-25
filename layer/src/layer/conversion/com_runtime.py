"""Office COM 专用工作线程（STA + 消息泵）。"""

from __future__ import annotations

import gc
import queue
import threading
import time
from collections.abc import Callable
from typing import Any, TypeVar

import psutil
import pythoncom
from loguru import logger

T = TypeVar("T")

_task_queue: queue.Queue = queue.Queue()
_office_thread: threading.Thread | None = None
_office_ready = threading.Event()
_thread_lock = threading.Lock()

_CLEANUP_GRACE_SECONDS = 3.0


def pump_com_messages(rounds: int = 30) -> None:
    """处理 COM 待处理消息，避免 Quit 后 RPC 长时间阻塞。"""
    for _ in range(rounds):
        pythoncom.PumpWaitingMessages()
        time.sleep(0.01)


def get_com_process_id(app: object | None) -> int | None:
    """获取 Office 应用实例对应的进程 ID。"""
    if app is None:
        return None
    try:
        import win32process

        _, pid = win32process.GetWindowThreadProcessId(int(app.Hwnd))
        return int(pid)
    except Exception:
        return None


def is_process_alive(pid: int | None) -> bool:
    """判断进程是否仍在运行。"""
    if pid is None:
        return False
    try:
        return psutil.pid_exists(pid)
    except Exception:
        return False


def kill_process(pid: int | None) -> None:
    """强制结束指定进程。"""
    if pid is None:
        return
    try:
        psutil.Process(pid).kill()
        logger.warning("已强制结束 Office 进程 pid={}", pid)
    except (psutil.NoSuchProcess, psutil.AccessDenied):
        pass
    except Exception as exc:
        logger.warning("结束 Office 进程 pid={} 失败: {}", pid, exc)


def wait_process_exit(pid: int | None, timeout: float = _CLEANUP_GRACE_SECONDS) -> bool:
    """
    在时限内泵送 COM 消息并等待进程退出。

    Returns:
        进程是否已退出。
    """
    if pid is None:
        pump_com_messages(10)
        return True

    deadline = time.perf_counter() + timeout
    while time.perf_counter() < deadline:
        if not is_process_alive(pid):
            return True
        pump_com_messages(5)
    return not is_process_alive(pid)


def _office_thread_main() -> None:
    pythoncom.CoInitialize()
    _office_ready.set()
    logger.debug("Office COM 专用线程已启动")
    try:
        while True:
            item = _task_queue.get()
            if item is None:
                break

            func, args, kwargs, done_event, result_box = item
            started_at = time.perf_counter()
            is_background = done_event is None
            try:
                if result_box is not None:
                    result_box[0] = func(*args, **kwargs)
                else:
                    func(*args, **kwargs)
            except Exception as exc:
                if result_box is not None:
                    result_box[1] = exc
                else:
                    logger.error("Office COM 后台任务失败 [{}]: {}", func.__name__, exc)
            finally:
                if done_event is not None:
                    done_event.set()
                if not is_background:
                    pump_com_messages(10)
                logger.debug(
                    "Office COM {}任务结束 [{}]，耗时 {:.2f}s",
                    "后台" if is_background else "同步",
                    func.__name__,
                    time.perf_counter() - started_at,
                )
    finally:
        pump_com_messages()
        pythoncom.CoUninitialize()
        logger.debug("Office COM 专用线程已退出")


def _ensure_office_thread() -> None:
    global _office_thread
    with _thread_lock:
        if _office_thread is not None and _office_thread.is_alive():
            return
        _office_ready.clear()
        _office_thread = threading.Thread(
            target=_office_thread_main,
            name="OfficeCOM",
            daemon=True,
        )
        _office_thread.start()
    if not _office_ready.wait(timeout=30):
        raise RuntimeError("Office COM 专用线程启动超时")


def schedule_office_task(func: Callable[..., Any], *args: Any, **kwargs: Any) -> None:
    """在 Office COM 线程上异步执行任务（调用方不等待）。"""
    _ensure_office_thread()
    _task_queue.put((func, args, kwargs, None, None))
    logger.debug("已提交 Office COM 后台任务 [{}]", func.__name__)


def run_on_office_thread(func: Callable[..., T], *args: Any, **kwargs: Any) -> T:
    """
    在 Office COM 专用线程上同步执行函数。

    调用方仅等待 ``func`` 返回；若需释放 COM 资源，应在 ``func`` 内通过
    ``schedule_office_task`` 提交后台清理任务。
    """
    _ensure_office_thread()
    done_event = threading.Event()
    result_box: list[Any] = [None, None]
    _task_queue.put((func, args, kwargs, done_event, result_box))
    if not done_event.wait(timeout=300):
        raise RuntimeError("Office COM 任务执行超时（300s）")

    if result_box[1] is not None:
        raise result_box[1]
    return result_box[0]


def release_com_object(obj: object | None) -> None:
    """显式释放 COM 对象引用。"""
    if obj is not None:
        del obj


def collect_com_garbage() -> None:
    """促使 COM 对象尽快析构。"""
    gc.collect()
