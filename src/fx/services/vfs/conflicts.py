"""新建节点时按冲突策略（``skip`` / ``overwrite`` / ``auto_rename``）消解同名。

策略实现只依赖 :class:`ConflictHost` 描述的目录树能力，落库动作仍由
:class:`~fx.services.virtual_fs.VirtualFsService` 承担，确保与手工新建走同一条路径
（含根下回收站置末等副作用）。
"""

from __future__ import annotations

from typing import Any, Protocol

from fx.domain.dtos import NodeDTO
from fx.domain.file_conflict import normalize_file_conflict_strategy
from fx.services.vfs.naming import unique_name
from fx.services.vfs.spec import VirtualFsError


class ConflictHost(Protocol):
    """冲突消解用例需要的目录树能力。"""

    def get(self, node_id: str) -> NodeDTO | None: ...

    def child_name_exists(self, parent_id: str | None, name: str, *, exclude_id: str | None = None) -> bool: ...

    def find_child_file_by_name(self, parent_id: str, filename: str) -> NodeDTO | None: ...

    def find_child_folder_by_name(self, parent_id: str, folder_name: str) -> NodeDTO | None: ...

    def create_folder(self, parent_id: str, name: str) -> NodeDTO: ...

    def create_file(
        self,
        parent_id: str,
        name: str,
        data: bytes | None = None,
        *,
        extra: dict[str, Any] | None = None,
    ) -> NodeDTO: ...

    def write_file_bytes(self, node_id: str, data: bytes) -> None: ...

    def merge_node_extra(self, node_id: str, patch: dict[str, Any]) -> NodeDTO: ...


class ConflictResolver:
    """按冲突策略创建文件夹或写入文件。"""

    def __init__(self, host: ConflictHost) -> None:
        self._host = host

    def create_folder(self, parent_id: str, name: str, conflict: str = "auto_rename") -> NodeDTO | None:
        """
        创建文件夹并按 ``conflict`` 处理与现有子节点重名。

        Returns:
            新建或已存在（``overwrite`` 且同名项为文件夹时返回该文件夹）的节点；
            ``skip`` 且已存在同名项时为 ``None``。
        """
        host = self._host
        name = (name or "").strip()
        if not name:
            raise VirtualFsError("文件夹名为空")
        policy = normalize_file_conflict_strategy(conflict)
        parent = host.get(parent_id)
        if parent is None or not parent.is_folder:
            raise VirtualFsError("父节点不存在或不是文件夹")

        if not host.child_name_exists(parent_id, name):
            return host.create_folder(parent_id, name)

        existing_file = host.find_child_file_by_name(parent_id, name)
        if existing_file is not None:
            if policy == "skip":
                return None
            if policy == "overwrite":
                msg = f"已存在同名文件「{name}」，无法用文件夹覆盖"
                raise VirtualFsError(msg)
            return host.create_folder(parent_id, unique_name(host, parent_id, name))

        existing_folder = host.find_child_folder_by_name(parent_id, name)
        if existing_folder is not None:
            if policy == "skip":
                return None
            if policy == "overwrite":
                return existing_folder
            return host.create_folder(parent_id, unique_name(host, parent_id, name))

        return host.create_folder(parent_id, name)

    def write_file(
        self,
        parent_id: str,
        desired_name: str,
        data: bytes,
        *,
        extra: dict[str, Any] | None = None,
        conflict: str = "auto_rename",
    ) -> NodeDTO | None:
        """
        在目录下写入文件，按 ``conflict`` 处理与现有子节点重名。

        Returns:
            新建或覆盖后的文件节点；策略为 ``skip`` 且已存在同名文件（或同名文件夹且选择跳过）时为 ``None``。
        """
        host = self._host
        parent = host.get(parent_id)
        if parent is None or not parent.is_folder:
            raise VirtualFsError("父节点不存在或不是文件夹")

        existing_file = host.find_child_file_by_name(parent_id, desired_name)
        if existing_file is not None:
            if conflict == "skip":
                return None
            if conflict == "overwrite":
                host.write_file_bytes(existing_file.id, data)
                if extra:
                    host.merge_node_extra(existing_file.id, extra)
                return host.get(existing_file.id)
            desired_name = unique_name(host, parent_id, desired_name)
        elif host.child_name_exists(parent_id, desired_name):
            if conflict == "skip":
                return None
            if conflict == "overwrite":
                msg = f"已存在同名文件夹「{desired_name}」，无法用文件覆盖"
                raise VirtualFsError(msg)
            desired_name = unique_name(host, parent_id, desired_name)

        return host.create_file(parent_id, desired_name, data, extra=extra)


__all__ = ["ConflictHost", "ConflictResolver"]
