"""
监视「系统默认程序打开」时写入的临时文件；在可读取时通知主线程回写 VFS。

对**已登记**的少量临时路径采用固定间隔的 mtime 轮询（Windows 下对整个 %TEMP% 做
watchfiles 递归监视易丢事件或路径大小写不一致导致过滤失败）。轮询间隔约 0.45s，
仅统计登记集合，开销可忽略。临时文件名须以 ``fx_open_``、``fx_docx_``、``fx_xlsx_open_``
等约定前缀开头才会被登记（见 ``_REGISTERED_TEMP_PREFIXES``）。
"""

from __future__ import annotations

import logging
import os
import tempfile
import threading
from pathlib import Path

from PySide6.QtCore import QObject, Signal

__all__ = ["ExternalTempSyncWatcher"]

_LOG = logging.getLogger(__name__)

# 与 system_open.write_temp_copy 及各调用方 ``prefix=`` 对齐
_REGISTERED_TEMP_PREFIXES: tuple[str, ...] = (
    "fx_open_",
    "fx_docx_",
    "fx_pdf_",
    "fx_docact_",
    "fx_layer_double_",
    "fx_docx2pdf_",
    "fx_xlsx_open_",
)


def _normalize_watch_key(path: str | Path) -> str:
    """
    Windows 下用 normcase 统一键，避免 watch/登记 resolve 大小写不一致导致 ``dict`` 查找失败。

    同时去掉 ``\\\\?\\`` 长路径前缀，便于与各类 API 返回的路径比较。
    """
    try:
        s = str(Path(path).resolve())
    except OSError:
        s = str(path)
    if os.name == "nt":
        if s.startswith("\\\\?\\"):
            s = s[4:]
            if s.upper().startswith("UNC\\"):
                s = "\\" + s[3:]
        s = os.path.normcase(s)
    return s


def _filename_matches_registered_prefix(name: str) -> bool:
    return any(name.startswith(p) for p in _REGISTERED_TEMP_PREFIXES)


class ExternalTempSyncWatcher(QObject):
    """
    后台线程中轮询已登记临时文件的 mtime；变更后发射 ``sync_pending``，由主线程读盘并写 VFS。
    """

    sync_pending = Signal(str, str)
    """``path_key``（与 :func:`_normalize_watch_key` 一致）, ``node_id``。"""

    def __init__(self, parent: QObject | None = None) -> None:
        super().__init__(parent)
        self._lock = threading.Lock()
        self._path_to_node: dict[str, str] = {}
        self._last_mtime_ns: dict[str, int | None] = {}
        self._stop = threading.Event()
        self._thread = threading.Thread(target=self._poll_loop, name="fx-temp-sync-poll", daemon=True)
        self._thread.start()

    def register(self, node_id: str, path: Path | str) -> None:
        """将已落盘的临时文件与虚拟节点绑定。"""
        resolved = Path(path).resolve()
        name = resolved.name
        if not _filename_matches_registered_prefix(name):
            _LOG.debug("跳过登记（非 fx 临时前缀）: %s", resolved)
            return
        key = _normalize_watch_key(resolved)
        with self._lock:
            self._path_to_node[key] = node_id
            try:
                self._last_mtime_ns[key] = resolved.stat().st_mtime_ns
            except OSError:
                self._last_mtime_ns[key] = None
        _LOG.debug("已登记外部临时编辑: node=%s path=%s key=%s", node_id, resolved, key)

    def unregister_path(self, path: Path | str) -> None:
        try:
            key = _normalize_watch_key(Path(path).resolve())
        except OSError:
            key = _normalize_watch_key(path)
        with self._lock:
            self._path_to_node.pop(key, None)
            self._last_mtime_ns.pop(key, None)

    def retry_path(self, path: Path | str) -> None:
        """本次同步读取失败时，将路径标记为待重试，下一轮轮询会再次发出同步请求。"""
        try:
            key = _normalize_watch_key(Path(path).resolve())
        except OSError:
            key = _normalize_watch_key(path)
        with self._lock:
            if key in self._path_to_node:
                self._last_mtime_ns[key] = None

    def shutdown(self) -> None:
        self._stop.set()

    def _poll_once(self) -> None:
        with self._lock:
            items = list(self._path_to_node.items())
        for key, node_id in items:
            if not _filename_matches_registered_prefix(Path(key).name):
                continue
            try:
                st = Path(key).stat()
            except OSError:
                continue
            mtime_ns = st.st_mtime_ns
            with self._lock:
                prev = self._last_mtime_ns.get(key)
                if prev is not None and prev == mtime_ns:
                    continue
                self._last_mtime_ns[key] = mtime_ns
            _LOG.debug("检测到临时文件变更: %s -> node %s", key, node_id)
            self.sync_pending.emit(key, node_id)

    def _poll_loop(self) -> None:
        while not self._stop.is_set():
            try:
                self._poll_once()
            except Exception:
                _LOG.exception("临时文件同步轮询异常")
            if self._stop.wait(timeout=0.45):
                return
