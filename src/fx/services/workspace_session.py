"""当前工作空间的进程内会话：注册表解析与 catalog 生命周期。"""

from __future__ import annotations

from pathlib import Path

from fx.domain.dtos import WorkspaceSummaryDTO
from fx.services.virtual_fs import VirtualFsService
from fx.services.workspace_catalog import WorkspaceCatalog
from fx.services.workspace_registry import WorkspaceRegistryService


class WorkspaceSessionError(RuntimeError):
    """工作空间不存在或尚未打开。"""


class WorkspaceSession:
    """
    持有当前打开的工作空间 id 与 :class:`WorkspaceCatalog`。

    UI 层只依赖本类提供的 ``catalog`` / ``vfs`` / ``workspace_root``，
    不再自行创建数据库会话或拼装工作区路径。
    """

    def __init__(self, registry: WorkspaceRegistryService) -> None:
        self._registry = registry
        self._workspace_id: str | None = None
        self._catalog: WorkspaceCatalog | None = None

    @property
    def workspace_id(self) -> str | None:
        return self._workspace_id

    @property
    def catalog(self) -> WorkspaceCatalog | None:
        return self._catalog

    @property
    def workspace_root(self) -> Path | None:
        return self._catalog.workspace_root if self._catalog is not None else None

    def vfs(self) -> VirtualFsService | None:
        return self._catalog.vfs() if self._catalog is not None else None

    def summary(self) -> WorkspaceSummaryDTO | None:
        if self._workspace_id is None:
            return None
        return self._registry.get(self._workspace_id)

    def require_catalog(self) -> WorkspaceCatalog:
        if self._catalog is None:
            raise WorkspaceSessionError("工作空间尚未打开")
        return self._catalog

    def require_vfs(self) -> VirtualFsService:
        return self.require_catalog().vfs()

    def open(self, workspace_id: str) -> WorkspaceCatalog:
        """打开注册表中的工作空间；成功后关闭上一个 catalog。"""
        summary = self._registry.get(workspace_id)
        if summary is None:
            raise WorkspaceSessionError(f"工作空间不存在: {workspace_id}")
        new_catalog = WorkspaceCatalog(Path(summary.root_path))
        previous = self._catalog
        self._workspace_id = workspace_id
        self._catalog = new_catalog
        self._registry.save_active_workspace_id(workspace_id)
        self._registry.mark_opened(workspace_id)
        if previous is not None:
            previous.close()
        return new_catalog

    def close(self) -> None:
        catalog = self._catalog
        self._catalog = None
        self._workspace_id = None
        if catalog is not None:
            catalog.close()


__all__ = ["WorkspaceSession", "WorkspaceSessionError"]
