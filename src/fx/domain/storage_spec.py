"""
存储键与 storage_key 约定（实现层遵守）。

P0 规范：
- 工作空间根目录下使用 ``data/blobs/<uuid>`` 存放由本程序管理的字节内容。
- ``VfsNode.storage_key`` 存相对 POSIX 风格路径（无 scheme），例如 ``data/blobs/8f3c...``。
- 禁止在 ``storage_key`` 中存储指向用户磁盘的绝对路径；从本地导入时必须复制到 ``data/blobs``。

后续可扩展 ``content://`` 等内部 scheme，由 StoragePort 解析。
"""

from __future__ import annotations

import uuid
from pathlib import PurePosixPath


def new_blob_rel_key() -> str:
    """生成新的 blob 相对路径键。"""
    return str(PurePosixPath("data", "blobs", str(uuid.uuid4())))
