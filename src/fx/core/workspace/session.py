"""当前工作空间的进程内会话：注册表解析与 catalog 生命周期。"""

from __future__ import annotations

import threading
from collections.abc import Callable
from pathlib import Path

from fx.core.workspace.context import WorkspaceContext, WorkspaceState
from fx.domain.dtos import WorkspaceSummaryDTO
from fx.core.vfs.service import VirtualFsError, VirtualFsService
from fx.core.workspace.catalog import WorkspaceCatalog
from fx.core.events.publisher import EventPublisherPort
from fx.core.workspace.registry import WorkspaceRegistryService
from fx.core.workspace.versions import ContentVersions

_WRITE_ALLOWED_STATES = frozenset({WorkspaceState.OPEN, WorkspaceState.QUIESCING})
"""``OPEN`` 允许新写入；``QUIESCING`` 仍允许同代次在跑任务写完，以便排空。"""


class WorkspaceSessionError(RuntimeError):
    """工作空间不存在、尚未打开，或当前状态不允许该操作。"""


class WorkspaceSession:
    """
    持有当前打开的工作空间 id 与 :class:`WorkspaceCatalog`。

    UI 层只依赖本类提供的 ``catalog`` / ``vfs`` / ``workspace_root``，
    不再自行创建数据库会话或拼装工作区路径。

    生命周期由本类强制：``CLOSED`` 才能 ``open()``；再次打开必须先
    ``QUIESCING -> DRAINING -> CLOSED``。``write_guard_for()`` 同时检查
    身份、代次和状态。
    """

    def __init__(self, registry: WorkspaceRegistryService) -> None:
        self._registry = registry
        self._workspace_id: str | None = None
        self._catalog: WorkspaceCatalog | None = None
        self._generation = 0
        self._state = WorkspaceState.CLOSED
        self._task_leases = 0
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
            current = self._current_context_unlocked()
            return current is not None and current.matches(context.workspace_id, context.generation)

    def accepts_new_tasks(self) -> bool:
        """仅 ``OPEN`` 接受新的 workspace-scoped 任务。"""
        with self._lock:
            return self._state is WorkspaceState.OPEN

    def acquire_task_lease(self) -> bool:
        """
        在生命周期锁内检查 ``OPEN`` 并登记任务租约。

        与 :meth:`begin_quiesce` 共用同一把锁，避免检查通过后状态已变成静默。
        调用方必须在任务结束时配对调用 :meth:`release_task_lease`。
        """
        with self._lock:
            if self._state is not WorkspaceState.OPEN:
                return False
            self._task_leases += 1
            return True

    def release_task_lease(self) -> None:
        """任务完成或取消后释放租约。多余释放会被忽略。"""
        with self._lock:
            if self._task_leases > 0:
                self._task_leases -= 1

    def active_task_leases(self) -> int:
        """当前仍持有的任务租约数。"""
        with self._lock:
            return self._task_leases

    def write_guard_for(self, context: WorkspaceContext) -> Callable[[], None]:
        """返回写入前检查。同时校验身份、代次和会话状态。"""

        def _guard() -> None:
            with self._lock:
                if self._state not in _WRITE_ALLOWED_STATES:
                    raise VirtualFsError("工作区当前状态不允许写入")
                current = self._current_context_unlocked()
                if current is None or not current.matches(context.workspace_id, context.generation):
                    raise VirtualFsError("工作区已重新打开，拒绝旧任务写入")

        return _guard

    def begin_quiesce(self) -> None:
        """切库或关窗前进入静默。已关闭时保持关闭。"""
        with self._lock:
            if self._state is WorkspaceState.OPEN:
                self._state = WorkspaceState.QUIESCING

    def abort_quiesce(self) -> None:
        """静默被取消，回到打开态。"""
        with self._lock:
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
    def events(self) -> EventPublisherPort | None:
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
        """
        打开注册表中的工作空间。

        仅 ``CLOSED`` 可以打开。已打开时调用方必须先完成
        ``QUIESCING -> DRAINING -> CLOSED``。注册表写入成功后才进入 ``OPEN``。
        打开失败时回到 ``CLOSED``，并恢复打开前的活动工作区标记。
        """
        with self._lock:
            if self._state is not WorkspaceState.CLOSED:
                raise WorkspaceSessionError("打开工作空间前必须先关闭当前会话")
        summary = self._registry.get(workspace_id)
        if summary is None:
            raise WorkspaceSessionError(f"工作空间不存在: {workspace_id}")

        with self._lock:
            if self._state is not WorkspaceState.CLOSED:
                raise WorkspaceSessionError("打开工作空间前必须先关闭当前会话")
            self._state = WorkspaceState.OPENING
            next_generation = self._generation + 1

        new_catalog: WorkspaceCatalog | None = None
        previous_active = self._registry.load_active_workspace_id()
        registry_touched = False
        try:
            # 换工作区时内容代次必须重来，否则旧节点的代次会让新工作区的去重判断错位。
            versions = ContentVersions()
            new_catalog = WorkspaceCatalog(Path(summary.root_path), versions=versions)
            opened = WorkspaceContext(
                workspace_id=workspace_id,
                generation=next_generation,
                root_path=Path(summary.root_path),
            )
            new_catalog.bind_identity(
                workspace_id,
                next_generation,
                write_guard=self.write_guard_for(opened),
            )
            vfs = new_catalog.vfs()
            vfs.recover_blob_commits()
            vfs.reclaim_orphan_blobs()
            # 注册表写完之前保持 OPENING，避免其他线程在打开尚未完成时拿到租约。
            registry_touched = True
            self._registry.save_active_workspace_id(workspace_id)
            self._registry.mark_opened(workspace_id)
            with self._lock:
                self._generation = next_generation
                self._workspace_id = workspace_id
                self._catalog = new_catalog
                self._state = WorkspaceState.OPEN
            return new_catalog
        except Exception:
            if new_catalog is not None:
                new_catalog.close()
            restore_error: Exception | None = None
            if registry_touched:
                try:
                    self._registry.save_active_workspace_id(previous_active)
                except Exception as exc:  # noqa: BLE001
                    restore_error = exc
            with self._lock:
                self._catalog = None
                self._workspace_id = None
                self._state = WorkspaceState.CLOSED
            if restore_error is not None:
                raise restore_error
            raise

    def close(self) -> None:
        """
        关闭当前 catalog 并回到 ``CLOSED``。

        ``OPEN`` 会先进入 ``QUIESCING``，再 ``DRAINING`` 释放资源。
        仍有任务租约时拒绝关闭，避免排空依赖界面调用顺序。
        """
        with self._lock:
            if self._state is WorkspaceState.CLOSED:
                return
            if self._task_leases:
                raise WorkspaceSessionError("仍有任务未结束，不能关闭工作区")
            if self._state is WorkspaceState.OPEN:
                self._state = WorkspaceState.QUIESCING
            self._state = WorkspaceState.DRAINING
            catalog = self._catalog
        if catalog is not None:
            catalog.close()
        with self._lock:
            self._catalog = None
            self._workspace_id = None
            self._state = WorkspaceState.CLOSED

    def _current_context_unlocked(self) -> WorkspaceContext | None:
        """在已持有 ``_lock`` 时读取当前身份。"""
        if self._workspace_id is None or self._catalog is None:
            return None
        return WorkspaceContext(
            workspace_id=self._workspace_id,
            generation=self._generation,
            root_path=self._catalog.workspace_root,
        )


__all__ = ["WorkspaceSession", "WorkspaceSessionError"]
