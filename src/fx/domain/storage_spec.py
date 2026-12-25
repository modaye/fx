"""
存储键与 storage_key 约定（实现层遵守）。

P0 规范：
- 工作空间根目录下使用 ``data/blobs/`` 存放由本程序管理的字节内容。
- ``VfsNode.storage_key`` 存相对 POSIX 风格路径（无 scheme），例如
  ``data/blobs/8f/8f3c...``。
- 禁止在 ``storage_key`` 中存储指向用户磁盘的绝对路径；从本地导入时必须复制到 ``data/blobs``。

## 为什么按内容摘要分桶

键由 SHA-256 生成，前两位做子目录，避免单目录堆几十万个文件。同样字节只存一份：
批量生成同一份模板输出、复制节点、反复保存同一内容都不再重复占空间。
键本身也是校验，读出来的内容与键对不上说明 blob 被外部改坏了。

后续可扩展 ``content://`` 等内部 scheme，由 StoragePort 解析。
"""

from __future__ import annotations

import uuid
from pathlib import PurePosixPath

BLOB_PREFIX = "data/blobs"
"""blob 根目录（相对工作空间根）。"""


def new_blob_rel_key() -> str:
    """生成新的 blob 相对路径键（随机）。内容已知时优先用内容寻址。"""
    return str(PurePosixPath("data", "blobs", str(uuid.uuid4())))


def blob_rel_key_for(digest: str) -> str:
    """
    按内容摘要给出 blob 相对路径。

    Args:
        digest: 十六进制摘要（``sha256`` 为 64 位）。只取前两位做子目录。

    Returns:
        形如 ``data/blobs/8f/8f3c...`` 的 POSIX 相对路径。
    """
    text = digest.strip().lower()
    if len(text) < 4:
        raise ValueError(f"摘要太短，无法分桶: {digest!r}")
    return str(PurePosixPath("data", "blobs", text[:2], text))


def digest_from_blob_key(rel_key: str) -> str | None:
    """从内容寻址的键里取回摘要。旧的 uuid 键返回 ``None``。"""
    parts = PurePosixPath(rel_key).parts
    if len(parts) != 4 or parts[:2] != ("data", "blobs"):
        return None
    bucket, name = parts[2], parts[3]
    if len(name) == 64 and name.startswith(bucket):
        return name
    return None


__all__ = [
    "BLOB_PREFIX",
    "blob_rel_key_for",
    "digest_from_blob_key",
    "new_blob_rel_key",
]
