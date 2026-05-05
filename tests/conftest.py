"""
目录树与虚拟文件系统测试的共享 fixture。

注意：fixture 结束时必须关闭 Session 并 dispose Engine，避免 Windows 下 SQLite 文件仍被占用。
"""

from __future__ import annotations

from collections.abc import Generator
from pathlib import Path

import pytest
from sqlmodel import Session

from fx.persistence.session import catalog_engine, init_catalog_db
from fx.services.virtual_fs import ROOT_NODE_ID, VirtualFsService
from fx.storage.port import StoragePort


@pytest.fixture
def workspace_root(tmp_path: Path) -> Path:
    """单个测试用隔离工作空间目录（含 catalog 与 data）。"""
    root = tmp_path / "workspace"
    root.mkdir()
    (root / "data").mkdir(parents=True)
    init_catalog_db(root)
    return root


@pytest.fixture
def vfs_fixture(workspace_root: Path) -> Generator[tuple[VirtualFsService, Session, Path], None, None]:
    """
    提供 ``VirtualFsService``、底层 ``Session``、工作空间根路径。

    Yields:
        (vfs, session, workspace_root)
    """
    engine = catalog_engine(workspace_root)
    session = Session(engine)
    try:
        vfs = VirtualFsService(session, StoragePort(workspace_root))
        yield vfs, session, workspace_root
    finally:
        session.close()
        engine.dispose()


@pytest.fixture
def vfs(vfs_fixture: tuple[VirtualFsService, Session, Path]) -> VirtualFsService:
    return vfs_fixture[0]


@pytest.fixture
def root_id() -> str:
    return ROOT_NODE_ID
