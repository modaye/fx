"""工作区目录库与文件服务的打开方式。界面通过这里进入，不再各自创建数据库会话。"""

from __future__ import annotations

from collections.abc import Callable, Iterator
from contextlib import contextmanager
from pathlib import Path

from sqlalchemy.engine import Engine
from sqlmodel import Session

from fx.persistence.session import catalog_engine
from fx.core.workspace.schema import ensure_catalog_schema
from fx.persistence.task_records import TaskRecordRepository
from fx.core.vfs.service import VirtualFsService
from fx.core.events.publisher import EventPublisherPort
from fx.core.workspace.snapshots import WorkspaceSnapshots
from fx.core.workspace.versions import ContentVersions
from fx.core.storage.blob_store import StoragePort


class WorkspaceCatalog:
    """
    一个工作区在进程内保持打开的目录库、存储端口和文件服务。

    内容代次与变更总线也挂在这里：``vfs()`` 每次都会新建 ``VirtualFsService``，
    代次若跟着实例走，另一个页签写出的代次就看不到，去重会失效。
    """

    def __init__(
        self,
        workspace_root: Path,
        *,
        versions: ContentVersions | None = None,
        events: EventPublisherPort | None = None,
    ) -> None:
        self.workspace_root = workspace_root.resolve()
        self._engine: Engine = catalog_engine(self.workspace_root)
        ensure_catalog_schema(self._engine)
        self.session = Session(self._engine)
        self._task_session = Session(self._engine)
        TaskRecordRepository(self._task_session).ensure_schema()
        self.storage = StoragePort(self.workspace_root)
        self.versions = versions if versions is not None else ContentVersions()
        self.events = events
        self.snapshots = WorkspaceSnapshots()
        """只读快照。工作线程拿它取字节，不碰本对象持有的会话。"""
        self.workspace_id: str | None = None
        self.generation: int = 0
        self.write_guard: Callable[[], None] | None = None

    def read_snapshot(self, node_id: str) -> bytes:
        """
        读某节点的当前内容，代次没变时复用上次读到的字节。

        主线程调用；返回值是不可变 ``bytes``，可以直接交给工作线程。
        """
        generation = self.versions.current(node_id)
        return self.snapshots.load(node_id, generation, lambda: self.vfs().read_file_bytes(node_id))

    def bind_identity(
        self,
        workspace_id: str,
        generation: int,
        *,
        write_guard: Callable[[], None] | None = None,
    ) -> None:
        """记下这次打开的工作区身份，供写入前校验。"""
        self.workspace_id = workspace_id
        self.generation = generation
        self.write_guard = write_guard

    def vfs(self) -> VirtualFsService:
        """用当前会话构造文件服务。会话由本对象持有，不要在外面关闭。"""
        return VirtualFsService(
            self.session,
            self.storage,
            versions=self.versions,
            events=self.events,
            workspace_id=self.workspace_id,
            workspace_generation=self.generation,
            write_guard=self.write_guard,
        )

    def worker_open_kwargs(self) -> dict[str, object]:
        """工作线程打开独立会话时要带上的身份、事件和代次。"""
        return {
            "versions": self.versions,
            "events": self.events,
            "workspace_id": self.workspace_id,
            "workspace_generation": self.generation,
            "write_guard": self.write_guard,
        }

    def expire_cached_nodes(self) -> None:
        """丢掉主会话里的节点缓存。工作线程写库后，主界面再读才能看到新行。"""
        self.session.expire_all()

    def task_record_repository(self) -> TaskRecordRepository:
        """当前工作区的任务历史仓储。使用独立会话，避免提交或回滚碰到 VFS 单元工作。"""
        return TaskRecordRepository(self._task_session)

    def close(self) -> None:
        """关闭目录库会话并释放引擎。会话关闭失败时仍释放引擎。"""
        self.snapshots.clear()
        close_error: BaseException | None = None
        try:
            self.session.close()
        except BaseException as exc:
            close_error = exc
        try:
            self._task_session.close()
        except BaseException as exc:
            if close_error is None:
                close_error = exc
            else:
                close_error.add_note(f"关闭任务记录会话失败: {exc}")
        finally:
            self._engine.dispose()
        if close_error is not None:
            raise close_error


@contextmanager
def open_workspace_vfs(
    workspace_root: Path,
    *,
    versions: ContentVersions | None = None,
    events: EventPublisherPort | None = None,
    workspace_id: str | None = None,
    workspace_generation: int | None = None,
    write_guard: Callable[[], None] | None = None,
) -> Iterator[VirtualFsService]:
    """
    短时打开工作区文件服务。退出时关闭会话并释放引擎。

    工作线程（批量生成、导入）可传入主窗口的 ``versions`` 与 ``events``，
    这样它写出的文件也能得到真实代次并通知界面；不传时行为与以前一致。
    """
    catalog = WorkspaceCatalog(workspace_root, versions=versions, events=events)
    if workspace_id is not None and workspace_generation is not None:
        catalog.bind_identity(
            workspace_id,
            workspace_generation,
            write_guard=write_guard,
        )
    elif write_guard is not None:
        catalog.write_guard = write_guard
    try:
        yield catalog.vfs()
    finally:
        catalog.close()


__all__ = ["WorkspaceCatalog", "open_workspace_vfs"]
