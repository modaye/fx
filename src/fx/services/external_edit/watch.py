"""已登记临时文件的变更发现。

只报告「这一代签名变了」。读到完整内容并写入工作区之前，调用方不得把它当成已同步。
"""

from __future__ import annotations

import logging
import os
import threading
from pathlib import Path

from PySide6.QtCore import QObject, Signal

__all__ = ["ALLOWED_TEMP_PREFIXES", "ExternalEditWatch", "is_allowed_temp_prefix"]

_LOG = logging.getLogger(__name__)

# 与 system_open.write_temp_copy 及各调用方 ``prefix=`` 对齐
ALLOWED_TEMP_PREFIXES: tuple[str, ...] = (
    "fx_open_",
    "fx_docx_",
    "fx_pdf_",
    "fx_docact_",
    "fx_layer_double_",
    "fx_docx2pdf_",
    "fx_xlsx_open_",
)


def is_allowed_temp_prefix(prefix: str) -> bool:
    """打开外部编辑时，临时文件前缀必须属于监听白名单。"""
    return prefix in ALLOWED_TEMP_PREFIXES


def _normalize_watch_key(path: str | Path) -> str:
    """
    Windows 下用 normcase 统一键，避免登记和轮询的大小写不一致。

    同时去掉 ``\\\\?\\`` 长路径前缀。
    """
    try:
        text = str(Path(path).resolve())
    except OSError:
        text = str(path)
    if os.name == "nt":
        if text.startswith("\\\\?\\"):
            text = text[4:]
            if text.upper().startswith("UNC\\"):
                text = "\\" + text[3:]
        text = os.path.normcase(text)
    return text


def _watch_key(path: str | Path) -> str:
    """登记表使用的路径键。文件暂时不存在时仍按原字符串归一化。"""
    try:
        return _normalize_watch_key(Path(path).resolve())
    except OSError:
        return _normalize_watch_key(path)


def watch_key(path: str | Path) -> str:
    """公开的路径归一化键：调用方比对「同一文件」时使用，保证与监听器一致。"""
    return _watch_key(path)


def _filename_matches_registered_prefix(name: str) -> bool:
    return any(name.startswith(prefix) for prefix in ALLOWED_TEMP_PREFIXES)


class ExternalEditWatch(QObject):
    """
    后台轮询已登记临时文件的修改时间与大小。

    ``sync_pending`` 只表示出现了新的一代变更。成功写入工作区后必须
    :meth:`acknowledge`；读取失败则 :meth:`retry_path`。
    """

    sync_pending = Signal(str, str, int)
    """``path_key``, ``node_id``, ``generation``。"""

    def __init__(self, parent: QObject | None = None, *, start_polling: bool = True) -> None:
        super().__init__(parent)
        self._lock = threading.Lock()
        self._path_to_node: dict[str, str] = {}
        self._node_to_path: dict[str, str] = {}
        self._last_signature: dict[str, tuple[int, int] | None] = {}
        self._inflight: dict[str, tuple[int, int]] = {}
        self._generation: dict[str, int] = {}
        self._stop = threading.Event()
        self._thread = threading.Thread(target=self._poll_loop, name="fx-external-edit-watch", daemon=True)
        if start_polling:
            self._thread.start()

    def find_existing_path_for_node(self, node_id: str) -> Path | None:
        """查找该节点仍有效的外部临时路径。文件已删除时清理登记并返回 ``None``。"""
        with self._lock:
            key = self._node_to_path.get(node_id)
        if key is None:
            return None
        path = Path(key)
        try:
            if path.is_file():
                return path
        except OSError:
            pass
        self.unregister_path(path)
        return None

    def has_unsynced_change(self, path: Path | str) -> bool:
        """磁盘签名已偏离登记基线，或这一代变更还在读取。此时不能用工作区字节覆盖。"""
        key = _watch_key(path)
        try:
            stat = Path(path).stat()
        except OSError:
            return True
        signature = (stat.st_mtime_ns, stat.st_size)
        with self._lock:
            if key not in self._path_to_node:
                return False
            if key in self._inflight:
                return True
            return self._last_signature.get(key) != signature

    def register(self, node_id: str, path: Path | str) -> None:
        """绑定临时文件与虚拟节点。同一节点只保留最新一条，并当作程序自己的写入。"""
        resolved = Path(path).resolve()
        if not _filename_matches_registered_prefix(resolved.name):
            _LOG.debug("跳过登记（非允许的临时前缀）: %s", resolved)
            return
        key = _normalize_watch_key(resolved)
        with self._lock:
            old_key = self._node_to_path.get(node_id)
            if old_key is not None and old_key != key:
                self._forget_key(old_key)
                _LOG.debug("同节点替换外部临时登记: node=%s old=%s new=%s", node_id, old_key, key)
            previous_node = self._path_to_node.get(key)
            if previous_node is not None and previous_node != node_id:
                if self._node_to_path.get(previous_node) == key:
                    self._node_to_path.pop(previous_node, None)
            self._path_to_node[key] = node_id
            self._node_to_path[node_id] = key
            self._inflight.pop(key, None)
            self._generation[key] = self._generation.get(key, 0) + 1
            try:
                stat = resolved.stat()
                self._last_signature[key] = (stat.st_mtime_ns, stat.st_size)
            except OSError:
                self._last_signature[key] = None
        _LOG.debug("已登记外部临时编辑: node=%s path=%s", node_id, resolved)

    def unregister_path(self, path: Path | str) -> None:
        key = _watch_key(path)
        with self._lock:
            node_id = self._path_to_node.pop(key, None)
            self._forget_key(key)
            if node_id is not None and self._node_to_path.get(node_id) == key:
                self._node_to_path.pop(node_id, None)

    def mark_inflight(self, path: Path | str, signature: tuple[int, int]) -> int | None:
        """手动同步前登记在途签名，返回这一代编号；路径未登记时返回 ``None``。"""
        key = _watch_key(path)
        with self._lock:
            if key not in self._path_to_node:
                return None
            generation = self._generation.get(key, 0) + 1
            self._generation[key] = generation
            self._inflight[key] = signature
            return generation

    def acknowledge(self, path: Path | str, generation: int) -> bool:
        """确认这一代变更已经成功写入工作区。过期的确认不会覆盖较新的保存。"""
        key = _watch_key(path)
        with self._lock:
            if self._generation.get(key) != generation:
                return False
            signature = self._inflight.pop(key, None)
            if signature is not None:
                self._last_signature[key] = signature
            return True

    def retry_path(self, path: Path | str, generation: int | None = None) -> None:
        """读取失败时清除这一代的在途标记，下一轮轮询会再次通知。"""
        key = _watch_key(path)
        with self._lock:
            if key not in self._path_to_node:
                return
            if generation is not None and self._generation.get(key) != generation:
                return
            self._inflight.pop(key, None)
            self._last_signature[key] = None

    def shutdown(self) -> None:
        self._stop.set()

    def registered_entries(self) -> list[tuple[str, Path]]:
        """当前登记的 ``(node_id, 临时文件路径)`` 列表；供退出前检查。"""
        with self._lock:
            items = list(self._node_to_path.items())
        out: list[tuple[str, Path]] = []
        for node_id, key in items:
            out.append((node_id, Path(key)))
        return out

    def unsynced_paths(self) -> list[Path]:
        """仍存在「外部已改但未写入工作区」的临时文件。"""
        with self._lock:
            keys = list(self._path_to_node.keys())
        out: list[Path] = []
        for key in keys:
            path = Path(key)
            if self.has_unsynced_change(path):
                out.append(path)
        return out

    def _forget_key(self, key: str) -> None:
        self._path_to_node.pop(key, None)
        self._last_signature.pop(key, None)
        self._inflight.pop(key, None)
        self._generation.pop(key, None)

    def _poll_once(self) -> None:
        with self._lock:
            items = list(self._path_to_node.items())
        for key, node_id in items:
            if not _filename_matches_registered_prefix(Path(key).name):
                continue
            try:
                stat = Path(key).stat()
            except OSError:
                continue
            signature = (stat.st_mtime_ns, stat.st_size)
            with self._lock:
                if self._last_signature.get(key) == signature:
                    continue
                if self._inflight.get(key) == signature:
                    continue
                self._inflight[key] = signature
                generation = self._generation.get(key, 0) + 1
                self._generation[key] = generation
            _LOG.debug("检测到临时文件变更: %s -> node %s gen=%s", key, node_id, generation)
            self.sync_pending.emit(key, node_id, generation)

    def _poll_loop(self) -> None:
        while not self._stop.is_set():
            try:
                self._poll_once()
            except Exception:
                _LOG.exception("外部编辑监听轮询异常")
            if self._stop.wait(timeout=0.45):
                return
