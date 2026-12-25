"""VFS 旁路文件钩子。

Core 只认识这组回调，不导入具体 Feature。地图标注等业务在启动时登记实现。
未登记时使用空实现，目录树操作保持原样。

钩子只给出计划：返回要与主节点一起改的旁路，不自己调用会提交的 VFS API。
真正的改名、移动、删除和复制由 :class:`~fx.core.vfs.service.VirtualFsService`
放进同一次单元工作。
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Protocol

from fx.domain.dtos import NodeDTO


@dataclass(frozen=True, slots=True)
class SidecarFollow:
    """一条旁路跟随计划：改名、换父目录，或两者都做。"""

    node_id: str
    name: str | None = None
    parent_id: str | None = None


@dataclass(frozen=True, slots=True)
class SidecarClonePlan:
    """复制主文件时，需要一并创建的旁路副本。"""

    source_sidecar_id: str | None = None
    sidecar_name: str | None = None
    sidecar_extra: dict[str, Any] = field(default_factory=dict)
    owner_extra_patch: dict[str, Any] = field(default_factory=dict)
    owner_link_key: str | None = None
    """主文件 extra 里指向旁路节点的键。复制出旁路后由 VFS 写入新 id。"""


class SidecarHooks(Protocol):
    """节点改名、移动、删除和复制时，规划隐藏旁路文件的跟随变更。"""

    def plan_rename(self, vfs: Any, node_id: str) -> tuple[SidecarFollow, ...]: ...

    def plan_move(self, vfs: Any, node_id: str) -> tuple[SidecarFollow, ...]: ...

    def plan_delete(self, vfs: Any, node_id: str) -> tuple[str, ...]: ...

    def plan_clone(self, vfs: Any, source_id: str, cloned_id: str) -> SidecarClonePlan: ...

    def prepare_clone_extra(self, extra: dict[str, Any]) -> dict[str, Any]: ...

    def is_hidden_sidecar(self, node: NodeDTO | None) -> bool: ...

    def relink_cloned_folder(self, vfs: Any, folder_id: str) -> None: ...


class NullSidecarHooks:
    """未登记业务钩子时的空实现。"""

    def plan_rename(self, vfs: Any, node_id: str) -> tuple[SidecarFollow, ...]:
        return ()

    def plan_move(self, vfs: Any, node_id: str) -> tuple[SidecarFollow, ...]:
        return ()

    def plan_delete(self, vfs: Any, node_id: str) -> tuple[str, ...]:
        return ()

    def plan_clone(self, vfs: Any, source_id: str, cloned_id: str) -> SidecarClonePlan:
        return SidecarClonePlan()

    def prepare_clone_extra(self, extra: dict[str, Any]) -> dict[str, Any]:
        return extra

    def is_hidden_sidecar(self, node: NodeDTO | None) -> bool:
        return False

    def relink_cloned_folder(self, vfs: Any, folder_id: str) -> None:
        return None


_HOOKS: SidecarHooks = NullSidecarHooks()


def set_sidecar_hooks(hooks: SidecarHooks) -> None:
    """登记当前进程使用的旁路钩子。"""
    global _HOOKS
    _HOOKS = hooks


def get_sidecar_hooks() -> SidecarHooks:
    """返回当前旁路钩子。"""
    return _HOOKS
