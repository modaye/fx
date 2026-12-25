"""VFS 旁路文件钩子。

Core 只认识这组回调，不导入具体 Feature。地图标注等业务在启动时登记实现。
未登记时使用空实现，目录树操作保持原样。
"""

from __future__ import annotations

from typing import Any, Protocol

from fx.domain.dtos import NodeDTO


class SidecarHooks(Protocol):
    """节点改名、移动、删除和复制时，同步隐藏旁路文件。"""

    def after_rename(self, vfs: Any, node_id: str) -> None: ...

    def after_move(self, vfs: Any, node_id: str) -> None: ...

    def before_delete(self, vfs: Any, node_id: str) -> None: ...

    def prepare_clone_extra(self, extra: dict[str, Any]) -> dict[str, Any]: ...

    def after_clone_file(self, vfs: Any, source_id: str, cloned_id: str) -> None: ...

    def is_hidden_sidecar(self, node: NodeDTO | None) -> bool: ...

    def relink_cloned_folder(self, vfs: Any, folder_id: str) -> None: ...


class NullSidecarHooks:
    """未登记业务钩子时的空实现。"""

    def after_rename(self, vfs: Any, node_id: str) -> None:
        return None

    def after_move(self, vfs: Any, node_id: str) -> None:
        return None

    def before_delete(self, vfs: Any, node_id: str) -> None:
        return None

    def prepare_clone_extra(self, extra: dict[str, Any]) -> dict[str, Any]:
        return extra

    def after_clone_file(self, vfs: Any, source_id: str, cloned_id: str) -> None:
        return None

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
