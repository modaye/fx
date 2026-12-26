"""基于 fsspec 的工作空间本地存储端口（相对 workspace_root 的键）。

## 为什么要临时文件替换

直接 ``open(path, "wb")`` 覆盖，写到一半崩溃或断电会留下半个 blob，节点还在但内容已经损坏。
这里先写同目录的 ``.tmp``，``flush`` + ``fsync`` 后再 ``os.replace`` 原子换名：
要么是旧内容，要么是完整新内容，不会出现中间态。

## 为什么可以内容寻址

``storage_key`` 由 :func:`fx.domain.storage_spec.blob_rel_key_for` 按内容摘要生成。
同样字节只落一份，批量生成同模板输出、复制节点都不再重复占空间；
路径本身就是校验，读出来的内容与键对不上说明文件被外部改坏了。
"""

from __future__ import annotations

import hashlib
import os
import tempfile
import threading
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path

import fsspec

from fx.domain.storage_spec import BLOB_PREFIX, blob_rel_key_for, digest_from_blob_key, is_managed_blob_key

__all__ = ["BlobIntegrityError", "StoragePort", "hold_workspace_blob_lock", "workspace_blob_lock"]

#: 小于这个大小的文件不缓冲整份内容，直接流式拷贝。
_HASH_CHUNK = 1 << 20

#: 按工作区根登记的进程内锁。主会话与工作线程会话共用同一份 blob 文件。
_WORKSPACE_BLOB_LOCKS: dict[str, threading.RLock] = {}
_WORKSPACE_BLOB_LOCKS_GUARD = threading.Lock()


def workspace_blob_lock(workspace_root: Path) -> threading.RLock:
    """
    返回该工作区的 blob 生命周期锁。

    锁粒度是工作区根，不是进程全局。可重入，便于 ``write_blob`` 与外层提交共用一把锁。
    """
    key = workspace_root.resolve().as_posix()
    with _WORKSPACE_BLOB_LOCKS_GUARD:
        lock = _WORKSPACE_BLOB_LOCKS.get(key)
        if lock is None:
            lock = threading.RLock()
            _WORKSPACE_BLOB_LOCKS[key] = lock
        return lock


@contextmanager
def hold_workspace_blob_lock(workspace_root: Path) -> Iterator[None]:
    """在工作区 blob 锁内执行写入、提交或回收。"""
    lock = workspace_blob_lock(workspace_root)
    lock.acquire()
    try:
        yield
    finally:
        lock.release()


class BlobIntegrityError(ValueError):
    """blob 字节与内容寻址键不一致，文件可能已被外部改坏。"""


class StoragePort:
    """
    将 ``storage_key``（POSIX 相对路径）映射为字节读写。

    使用 fsspec ``file`` 协议，根目录为当前工作空间根路径。
    """

    def __init__(self, workspace_root: Path) -> None:
        self._root = workspace_root.resolve()
        self._fs = fsspec.filesystem("file", auto_mkdir=True)

    @property
    def workspace_root(self) -> Path:
        """当前存储端口绑定的工作空间根目录。"""
        return self._root

    def _abs_posix(self, rel_key: str) -> str:
        """把托管 blob 键解析到工作区根下；非托管键或越界路径一律拒绝。"""
        if not is_managed_blob_key(rel_key):
            raise ValueError(f"非法 storage_key，不是托管 blob 键: {rel_key!r}")
        p = (self._root / rel_key).resolve()
        try:
            p.relative_to(self._root)
        except ValueError as e:
            raise ValueError(f"非法 storage_key，拒绝越界路径: {rel_key!r}") from e
        return p.as_posix()

    def exists(self, rel_key: str) -> bool:
        return Path(self._abs_posix(rel_key)).is_file()

    def read_bytes(self, rel_key: str) -> bytes:
        path = Path(self._abs_posix(rel_key))
        with self._fs.open(path.as_posix(), mode="rb") as f:
            data = f.read()
        self._verify_content_address(rel_key, path, data)
        return data

    def write_bytes(self, rel_key: str, data: bytes) -> None:
        """原子写入：先落临时文件，再换名。崩溃不会留下半个文件。"""
        with hold_workspace_blob_lock(self._root):
            path = Path(self._abs_posix(rel_key))
            path.parent.mkdir(parents=True, exist_ok=True)
            fd, tmp_name = tempfile.mkstemp(dir=path.parent, prefix=".fx-tmp-", suffix=".part")
            tmp = Path(tmp_name)
            try:
                with os.fdopen(fd, "wb") as handle:
                    handle.write(data)
                    handle.flush()
                    os.fsync(handle.fileno())
                os.replace(tmp, path)
            except BaseException:
                tmp.unlink(missing_ok=True)
                raise

    def remove_file(self, rel_key: str) -> None:
        with hold_workspace_blob_lock(self._root):
            path = Path(self._abs_posix(rel_key))
            if path.is_file():
                path.unlink()

    # ------------------------------------------------------------ 内容寻址

    def blob_key_for_bytes(self, data: bytes) -> str:
        """按内容摘要给出 blob 键。同样字节永远得到同一个键。"""
        return blob_rel_key_for(hashlib.sha256(data).hexdigest())

    def blob_key_for_file(self, source: Path) -> str:
        """按文件内容给出 blob 键，不把整份文件读进内存。"""
        digest = hashlib.sha256()
        with source.open("rb") as handle:
            while chunk := handle.read(_HASH_CHUNK):
                digest.update(chunk)
        return blob_rel_key_for(digest.hexdigest())

    def write_blob(self, data: bytes) -> str:
        """
        按内容寻址写入，返回 ``storage_key``。

        已经存在时核对内容摘要后再复用，不能只凭文件大小判断。
        批量生成同一份输出只占一份空间。
        """
        with hold_workspace_blob_lock(self._root):
            rel_key = self.blob_key_for_bytes(data)
            path = Path(self._abs_posix(rel_key))
            if path.is_file():
                self._verify_existing_blob(rel_key, path)
                return rel_key
            self.write_bytes(rel_key, data)
            return rel_key

    def copy_file_into_blob(self, source: Path) -> str:
        """把本地文件按内容寻址复制进来，返回 ``storage_key``。哈希与复制同一趟完成。"""
        with hold_workspace_blob_lock(self._root):
            staging_dir = self._root / BLOB_PREFIX
            staging_dir.mkdir(parents=True, exist_ok=True)
            fd, tmp_name = tempfile.mkstemp(dir=staging_dir, prefix=".fx-tmp-", suffix=".part")
            tmp = Path(tmp_name)
            digest = hashlib.sha256()
            try:
                with source.open("rb") as src, os.fdopen(fd, "wb") as dst:
                    while chunk := src.read(_HASH_CHUNK):
                        digest.update(chunk)
                        dst.write(chunk)
                    dst.flush()
                    os.fsync(dst.fileno())
                rel_key = blob_rel_key_for(digest.hexdigest())
                path = Path(self._abs_posix(rel_key))
                if path.is_file():
                    tmp.unlink(missing_ok=True)
                    self._verify_existing_blob(rel_key, path)
                    return rel_key
                path.parent.mkdir(parents=True, exist_ok=True)
                os.replace(tmp, path)
            except BaseException:
                tmp.unlink(missing_ok=True)
                raise
            stored = path.read_bytes()
            self._verify_content_address(rel_key, path, stored)
            return rel_key

    def _verify_existing_blob(self, rel_key: str, path: Path) -> None:
        """复用已有 blob 前核对其字节与键一致。"""
        data = path.read_bytes()
        self._verify_content_address(rel_key, path, data)

    def _verify_content_address(self, rel_key: str, path: Path, data: bytes) -> None:
        """
        内容寻址键必须与字节摘要一致。

        读路径已经拿到全部字节，再哈希一次即可核对。非内容寻址的旧键没有摘要可对，直接放过。
        ``path`` 仅用于错误信息。
        """
        expected = digest_from_blob_key(rel_key)
        if expected is None:
            return
        actual = hashlib.sha256(data).hexdigest()
        if actual != expected:
            raise BlobIntegrityError(
                f"blob 内容与键不一致: {rel_key} ({path}) 期望 {expected} 实际 {actual}"
            )

    @property
    def blobs_root(self) -> Path:
        """blob 目录，供备份与清理使用。"""
        return self._root / BLOB_PREFIX
