"""基于 fsspec 的工作空间本地存储端口（相对 workspace_root 的键）。"""

from __future__ import annotations

from pathlib import Path

import fsspec


class StoragePort:
    """
    将 ``storage_key``（POSIX 相对路径）映射为字节读写。

    使用 fsspec ``file`` 协议，根目录为当前工作空间根路径。
    """

    def __init__(self, workspace_root: Path) -> None:
        self._root = workspace_root.resolve()
        self._fs = fsspec.filesystem("file", auto_mkdir=True)

    def _abs_posix(self, rel_key: str) -> str:
        p = (self._root / rel_key).resolve()
        try:
            p.relative_to(self._root)
        except ValueError as e:
            raise ValueError(f"非法 storage_key，拒绝越界路径: {rel_key!r}") from e
        return p.as_posix()

    def exists(self, rel_key: str) -> bool:
        return Path(self._abs_posix(rel_key)).is_file()

    def read_bytes(self, rel_key: str) -> bytes:
        path = self._abs_posix(rel_key)
        with self._fs.open(path, mode="rb") as f:
            return f.read()

    def write_bytes(self, rel_key: str, data: bytes) -> None:
        path = self._abs_posix(rel_key)
        Path(path).parent.mkdir(parents=True, exist_ok=True)
        with self._fs.open(path, mode="wb") as f:
            f.write(data)

    def remove_file(self, rel_key: str) -> None:
        path = Path(self._abs_posix(rel_key))
        if path.is_file():
            path.unlink()
