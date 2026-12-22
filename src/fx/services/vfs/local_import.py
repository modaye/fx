"""把本地文件或目录树复制进工作空间（不保留外部引用）。

读取失败时的「重试/跳过」交互由调用方回调决定，本模块只负责按回调结果推进；
落库与命名冲突消解仍走 :class:`ImportHost` 描述的宿主能力，与手工新建同一条路径。
目录联接、符号链接不会被跟随，避免把导入拖进环。
"""

from __future__ import annotations

import os
from collections.abc import Callable, Iterator
from pathlib import Path
from typing import Any, Protocol

from fx.domain.dtos import NodeDTO
from fx.domain.local_import import should_skip_local_import_filename
from fx.services.vfs.spec import ImportCancelled, VirtualFsError


class ImportHost(Protocol):
    """本地导入用例需要的目录树能力。"""

    def get(self, node_id: str) -> NodeDTO | None: ...

    def child_name_exists(self, parent_id: str | None, name: str, *, exclude_id: str | None = None) -> bool: ...

    def create_folder(self, parent_id: str, name: str) -> NodeDTO: ...

    def create_folder_resolving_name_conflict(
        self,
        parent_id: str,
        name: str,
        conflict: str = "auto_rename",
    ) -> NodeDTO | None: ...

    def write_file_resolving_name_conflict(
        self,
        parent_id: str,
        desired_name: str,
        data: bytes,
        *,
        extra: dict[str, Any] | None = None,
        conflict: str = "auto_rename",
    ) -> NodeDTO | None: ...


def is_link_like(path: Path) -> bool:
    """符号链接、目录联接和其它重解析点都不跟随。"""
    try:
        if path.is_symlink():
            return True
        isjunction = getattr(os.path, "isjunction", None)
        if callable(isjunction) and isjunction(path):
            return True
    except OSError:
        return True
    return False


def iter_import_files(root: Path) -> Iterator[Path]:
    """按导入规则遍历目录中的普通文件：不跟随链接，跳过 Office 锁文件。"""
    stack = [root]
    seen: set[Path] = set()
    while stack:
        current = stack.pop()
        try:
            resolved = current.resolve()
        except OSError:
            continue
        if resolved in seen:
            continue
        seen.add(resolved)
        try:
            children = list(current.iterdir())
        except OSError:
            continue
        for child in children:
            if is_link_like(child):
                continue
            if child.is_dir():
                stack.append(child)
            elif child.is_file() and not should_skip_local_import_filename(child.name):
                yield child


class LocalImporter:
    """按目录树递归导入本地路径。"""

    def __init__(self, host: ImportHost) -> None:
        self._host = host

    def import_path(
        self,
        source: Path,
        target_parent_id: str,
        *,
        file_extra: dict[str, Any] | None = None,
        on_file_imported: Callable[[str], None] | None = None,
        on_file_read_error: Callable[[Path, Exception], str] | None = None,
        conflict: str = "auto_rename",
        cancel_check: Callable[[], bool] | None = None,
    ) -> NodeDTO | None:
        """
        将单个文件或整个目录树复制到 ``target_parent_id`` 下。

        ``file_extra`` 写入该文件节点。工作表选择由调用方先编成 extra。
        单文件导入时若以 ``~$`` 开头（Office 临时锁文件），直接返回 ``None`` 且不读盘。
        """
        host = self._host
        if is_link_like(source):
            raise VirtualFsError(f"不能导入符号链接或目录联接：{source.name}")
        source = source.resolve()
        if not source.exists():
            raise VirtualFsError("本地路径不存在")
        parent = host.get(target_parent_id)
        if parent is None or not parent.is_folder:
            raise VirtualFsError("目标父节点无效")
        if cancel_check and cancel_check():
            raise ImportCancelled()

        if source.is_file() and should_skip_local_import_filename(source.name):
            return None

        if source.is_file():
            while True:
                try:
                    data = source.read_bytes()
                    break
                except (OSError, PermissionError) as e:
                    if on_file_read_error is None:
                        raise
                    decision = on_file_read_error(source, e)
                    if decision == "retry":
                        if cancel_check and cancel_check():
                            raise ImportCancelled()
                        continue
                    if decision == "skip":
                        if on_file_imported is not None:
                            on_file_imported(source.name)
                        return None
                    raise ImportCancelled()
            dto = host.write_file_resolving_name_conflict(
                target_parent_id,
                source.name,
                data,
                extra=file_extra,
                conflict=conflict,
            )
            if on_file_imported is not None:
                on_file_imported(source.name)
            return dto

        if source.is_dir():
            return self._import_dir_recursive(
                source,
                target_parent_id,
                file_extra=file_extra,
                on_file_imported=on_file_imported,
                on_file_read_error=on_file_read_error,
                conflict=conflict,
                cancel_check=cancel_check,
            )

        raise VirtualFsError("不支持的路径类型")

    def _import_dir_recursive(
        self,
        dir_path: Path,
        parent_id: str,
        *,
        file_extra: dict[str, Any] | None = None,
        on_file_imported: Callable[[str], None] | None = None,
        on_file_read_error: Callable[[Path, Exception], str] | None = None,
        conflict: str = "auto_rename",
        cancel_check: Callable[[], bool] | None = None,
        seen: set[Path] | None = None,
    ) -> NodeDTO | None:
        if cancel_check and cancel_check():
            raise ImportCancelled()
        visited = seen if seen is not None else set()
        try:
            resolved = dir_path.resolve()
        except OSError as exc:
            raise VirtualFsError(f"无法读取目录: {dir_path}") from exc
        if resolved in visited:
            return None
        visited.add(resolved)
        folder = self._host.create_folder_resolving_name_conflict(parent_id, dir_path.name, conflict)
        if folder is None:
            return None
        for child in sorted(dir_path.iterdir(), key=lambda p: p.name.lower()):
            if cancel_check and cancel_check():
                raise ImportCancelled()
            if is_link_like(child):
                continue
            if child.is_dir():
                self._import_dir_recursive(
                    child,
                    folder.id,
                    file_extra=file_extra,
                    on_file_imported=on_file_imported,
                    on_file_read_error=on_file_read_error,
                    conflict=conflict,
                    cancel_check=cancel_check,
                    seen=visited,
                )
            elif child.is_file():
                if should_skip_local_import_filename(child.name):
                    continue
                self.import_path(
                    child,
                    folder.id,
                    file_extra=file_extra,
                    on_file_imported=on_file_imported,
                    on_file_read_error=on_file_read_error,
                    conflict=conflict,
                    cancel_check=cancel_check,
                )
        return folder


__all__ = ["ImportHost", "LocalImporter", "is_link_like", "iter_import_files"]
