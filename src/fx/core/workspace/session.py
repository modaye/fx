"""当前工作空间的进程内会话：注册表解析与 catalog 生命周期。"""

from __future__ import annotations

import threading
from pathlib import Path

from fx.core.workspace.context import WorkspaceContext, WorkspaceState
from fx.domain.dtos import WorkspaceSummaryDTO
from fx.core.vfs.service import VirtualFsError, VirtualFsService
from fx.core.workspace.catalog import WorkspaceCatalog
from fx.core.events.publisher import EventPublisher
from fx.core.workspace.registry import WorkspaceRegistryService
from fx.core.workspace.versions import ContentVersions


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
        self._generation = 0
        self._state = WorkspaceState.CLOSED
        self._lock = threading.Lock()

    @property
    def workspace_id(self) -> str | None:
        return self._workspace_id

    @property
    def generation(self) -> int:
        """当前这次打开的代次。关闭后仍保留最后一次代次。"""
        return self._generation

    @property
    def state(self) -> WorkspaceState:
        return self._state

    @property
    def context(self) -> WorkspaceContext | None:
        """当前打开的工作区身份。未打开时为 ``None``。"""
        if self._workspace_id is None or self._catalog is None:
            return None
        return WorkspaceContext(
            workspace_id=self._workspace_id,
            generation=self._generation,
            root_path=self._catalog.workspace_root,
        )

    def accepts(self, context: WorkspaceContext) -> bool:
        """当前打开是否仍是任务启动时复制的那一次。"""
        with self._lock:
            current = self.context
            return current is not None and current.matches(context.workspace_id, context.generation)

    def write_guard_for(self, context: WorkspaceContext):
        """返回写入前检查。工作区已切换或重新打开时拒绝旧任务。"""

        def _guard() -> None:
            if not self.accepts(context):
                raise VirtualFsError("工作区已重新打开，拒绝旧任务写入")

        return _guard

    def begin_quiesce(self) -> None:
        """切库或关窗前进入静默。已关闭时保持关闭。"""
        if self._state is WorkspaceState.OPEN:
            self._state = WorkspaceState.QUIESCING

    def abort_quiesce(self) -> None:
        """静默被取消，回到打开态。"""
        if self._state is WorkspaceState.QUIESCING and self._catalog is not None:
            self._state = WorkspaceState.OPEN

    @property
    def catalog(self) -> WorkspaceCatalog | None:
        return self._catalog

    @property
    def workspace_root(self) -> Path | None:
        return self._catalog.workspace_root if self._catalog is not None else None

    def vfs(self) -> VirtualFsService | None:
        return self._catalog.vfs() if self._catalog is not None else None

    @property
    def events(self) -> EventPublisher | None:
        """当前工作区的变更总线；未打开时为 ``None``。"""
        return self._catalog.events if self._catalog is not None else None

    @property
    def versions(self) -> ContentVersions | None:
        """当前工作区的内容代次；未打开时为 ``None``。"""
        return self._catalog.versions if self._catalog is not None else None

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
        previous = self._catalog
        self._state = WorkspaceState.OPENING
        # 换工作区时内容代次必须重来，否则旧节点的代次会让新工作区的去重判断错位。
        versions = ContentVersions()
        new_catalog = WorkspaceCatalog(Path(summary.root_path), versions=versions)
        self._generation += 1
        opened = WorkspaceContext(
            workspace_id=workspace_id,
            generation=self._generation,
            root_path=Path(summary.root_path),
        )
        new_catalog.bind_identity(
            workspace_id,
            self._generation,
            write_guard=self.write_guard_for(opened),
        )
        vfs = new_catalog.vfs()
        vfs.recover_blob_commits()
        vfs.reclaim_orphan_blobs()
        self._workspace_id = workspace_id
        self._catalog = new_catalog
        self._state = WorkspaceState.OPEN
        self._registry.save_active_workspace_id(workspace_id)
        self._registry.mark_opened(workspace_id)
        if previous is not None:
            previous.close()
        return new_catalog

    def close(self) -> None:
        catalog = self._catalog
        self._state = WorkspaceState.DRAINING
        self._catalog = None
        self._workspace_id = None
        self._state = WorkspaceState.CLOSED
        if catalog is not None:
            catalog.close()

__all__ = ["WorkspaceSession", "WorkspaceSessionError"]
