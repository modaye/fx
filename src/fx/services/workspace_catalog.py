"""工作区目录库与文件服务的打开方式。界面通过这里进入，不再各自创建数据库会话。"""

from __future__ import annotations

from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path

from sqlalchemy.engine import Engine
from sqlmodel import Session

from fx.persistence.session import catalog_engine
from fx.services.virtual_fs import VirtualFsService
from fx.storage.port import StoragePort


class WorkspaceCatalog:
    """一个工作区在进程内保持打开的目录库、存储端口和文件服务。"""

    def __init__(self, workspace_root: Path) -> None:
        self.workspace_root = workspace_root.resolve()
        self._engine: Engine = catalog_engine(self.workspace_root)
        self.session = Session(self._engine)
        self.storage = StoragePort(self.workspace_root)

    def vfs(self) -> VirtualFsService:
        """用当前会话构造文件服务。会话由本对象持有，不要在外面关闭。"""
        return VirtualFsService(self.session, self.storage)

    def close(self) -> None:
        """关闭目录库会话并释放引擎。"""
        self.session.close()
        self._engine.dispose()


@contextmanager
def open_workspace_vfs(workspace_root: Path) -> Iterator[VirtualFsService]:
    """短时打开工作区文件服务。退出时关闭会话并释放引擎。"""
    catalog = WorkspaceCatalog(workspace_root)
    try:
        yield catalog.vfs()
    finally:
        catalog.close()


__all__ = ["WorkspaceCatalog", "open_workspace_vfs"]
