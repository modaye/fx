"""工作区目录库与文件服务的打开方式。界面通过这里进入，不再各自创建数据库会话。"""

from __future__ import annotations

from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path

from sqlalchemy.engine import Engine
from sqlmodel import Session

from fx.persistence.session import catalog_engine
from fx.services.virtual_fs import VirtualFsService
from fx.services.workspace_events import ContentVersions, WorkspaceEvents, WorkspaceSnapshots
from fx.storage.port import StoragePort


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
        events: WorkspaceEvents | None = None,
    ) -> None:
        self.workspace_root = workspace_root.resolve()
        self._engine: Engine = catalog_engine(self.workspace_root)
        self.session = Session(self._engine)
        self.storage = StoragePort(self.workspace_root)
        self.versions = versions if versions is not None else ContentVersions()
        self.events = events
        self.snapshots = WorkspaceSnapshots()
        """只读快照。工作线程拿它取字节，不碰本对象持有的会话。"""

    def read_snapshot(self, node_id: str) -> bytes:
        """
        读某节点的当前内容，代次没变时复用上次读到的字节。

        主线程调用；返回值是不可变 ``bytes``，可以直接交给工作线程。
        """
        generation = self.versions.current(node_id)
        return self.snapshots.load(node_id, generation, lambda: self.vfs().read_file_bytes(node_id))

    def vfs(self) -> VirtualFsService:
        """用当前会话构造文件服务。会话由本对象持有，不要在外面关闭。"""
        return VirtualFsService(
            self.session,
            self.storage,
            versions=self.versions,
            events=self.events,
        )

    def close(self) -> None:
        """关闭目录库会话并释放引擎。"""
        self.snapshots.clear()
        self.session.close()
        self._engine.dispose()


@contextmanager
def open_workspace_vfs(
    workspace_root: Path,
    *,
    versions: ContentVersions | None = None,
    events: WorkspaceEvents | None = None,
) -> Iterator[VirtualFsService]:
    """
    短时打开工作区文件服务。退出时关闭会话并释放引擎。

    工作线程（批量生成、导入）可传入主窗口的 ``versions`` 与 ``events``，
    这样它写出的文件也能得到真实代次并通知界面；不传时行为与以前一致。
    """
    catalog = WorkspaceCatalog(workspace_root, versions=versions, events=events)
    try:
        yield catalog.vfs()
    finally:
        catalog.close()


__all__ = ["WorkspaceCatalog", "open_workspace_vfs"]
