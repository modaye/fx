"""节点命名规则：可落盘校验、同名比较与冲突名生成。

文件系统名称在 Windows 上大小写不敏感，且部分字符无法落盘；这些判定既服务于用户手工新建/重命名，
也服务于批量导入与副本生成，因此统一放在这里，避免各处 ``.lower()`` 口径漂移。
"""

from __future__ import annotations

import sys
import uuid
from collections.abc import Sequence
from pathlib import Path
from typing import Protocol

from fx.domain.dtos import NodeDTO
from fx.domain.windows_filename import windows_filename_problem
from fx.core.vfs.spec import VirtualFsError


class NameIndex(Protocol):
    """「某目录下是否已有同名子节点」的查询能力；``NodeRepository`` 与 VFS 服务都满足它。"""

    def child_name_exists(self, parent_id: str | None, name: str, *, exclude_id: str | None = None) -> bool: ...


def fs_names_are_case_insensitive() -> bool:
    """当前平台的文件名是否按大小写不敏感比较。测试可替换这一处。"""
    return sys.platform == "win32"


def same_fs_name(a: str, b: str) -> bool:
    """同名比较：Windows 下忽略大小写。"""
    if fs_names_are_case_insensitive():
        return a.casefold() == b.casefold()
    return a == b


def accept_node_name(name: str) -> str:
    """去掉首尾空白，并拒绝 Windows 无法落盘的名称。"""
    text = (name or "").strip()
    problem = windows_filename_problem(text)
    if problem:
        raise VirtualFsError(problem)
    return text


def find_child_by_name(children: Sequence[NodeDTO], wanted: str, *, folder: bool) -> NodeDTO | None:
    """在**直接**子节点里按名称查找文件（``folder=False``）或文件夹；空白名称视为未命中。"""
    want = wanted.strip()
    if not want:
        return None
    for ch in children:
        if ch.is_folder is not folder:
            continue
        if same_fs_name(ch.name, want):
            return ch
    return None


def unique_name(index: NameIndex, parent_id: str, desired: str) -> str:
    """在 ``parent_id`` 下为 ``desired`` 生成不冲突的名称（保留扩展名，插入 8 位十六进制后缀）。"""
    if not index.child_name_exists(parent_id, desired):
        return desired
    base = desired
    ext = ""
    if "." in desired and not desired.startswith("."):
        stem, ext_part = desired.rsplit(".", 1)
        base = stem
        ext = "." + ext_part
    for _ in range(256):
        candidate = f"{base}_{uuid.uuid4().hex[:8]}{ext}"
        if not index.child_name_exists(parent_id, candidate):
            return candidate
    raise VirtualFsError("无法生成唯一文件名")


def copy_name(index: NameIndex, parent_id: str, original: str) -> str:
    """生成 ``a copy.ext`` / ``a copy(1).ext`` 风格的副本名称。"""
    p = Path(original)
    if p.suffix and original != p.suffix:
        stem = original[: -len(p.suffix)]
        suffix = p.suffix
    else:
        stem = original
        suffix = ""
    first = f"{stem} copy{suffix}"
    if not index.child_name_exists(parent_id, first):
        return first
    for i in range(1, 10000):
        candidate = f"{stem} copy({i}){suffix}"
        if not index.child_name_exists(parent_id, candidate):
            return candidate
    raise VirtualFsError("无法生成副本名称")


__all__ = [
    "NameIndex",
    "accept_node_name",
    "copy_name",
    "find_child_by_name",
    "same_fs_name",
    "unique_name",
]
