"""SQLite 引擎与会话：全局注册库 + 每工作空间 catalog。"""

from __future__ import annotations

from collections.abc import Generator
from contextlib import contextmanager
from pathlib import Path

from sqlalchemy.engine import Engine
from sqlmodel import Session, SQLModel, create_engine

_registry_engines: dict[str, Engine] = {}


def registry_db_path(app_data_dir: Path) -> Path:
    return app_data_dir / "registry.db"


def catalog_db_path(workspace_root: Path) -> Path:
    return workspace_root / "catalog.db"


def registry_engine(app_data_dir: Path) -> Engine:
    """按应用数据目录缓存注册库引擎：同一目录复用，不同目录（测试隔离）互不干扰。"""
    app_data_dir.mkdir(parents=True, exist_ok=True)
    path = registry_db_path(app_data_dir).resolve()
    key = path.as_posix()
    eng = _registry_engines.get(key)
    if eng is None:
        eng = create_engine(
            f"sqlite:///{key}",
            echo=False,
            connect_args={"check_same_thread": False},
        )
        _registry_engines[key] = eng
    return eng


def catalog_engine(workspace_root: Path) -> Engine:
    """给定工作空间根目录，返回其 catalog 引擎。"""
    workspace_root.mkdir(parents=True, exist_ok=True)
    path = catalog_db_path(workspace_root)
    url = f"sqlite:///{path.as_posix()}"
    return create_engine(
        url,
        echo=False,
        connect_args={"check_same_thread": False},
    )


@contextmanager
def registry_session(app_data_dir: Path) -> Generator[Session, None, None]:
    eng = registry_engine(app_data_dir)
    with Session(eng) as session:
        yield session


@contextmanager
def catalog_session(workspace_root: Path) -> Generator[Session, None, None]:
    """短时打开工作空间 catalog 会话；退出时释放引擎，Windows 下避免 catalog.db 被占用。"""
    eng = catalog_engine(workspace_root)
    try:
        with Session(eng) as session:
            yield session
    finally:
        eng.dispose()


def init_registry_db(app_data_dir: Path) -> None:
    """创建全局注册表结构，并给已有库补上最近打开时间列。"""
    from fx.persistence.tables import WorkspaceRow

    eng = registry_engine(app_data_dir)
    SQLModel.metadata.create_all(eng, tables=[WorkspaceRow.__table__])
    _ensure_workspace_last_opened_column(eng)


def _ensure_workspace_last_opened_column(engine: Engine) -> None:
    """老注册库的 ``workspace`` 表没有 ``last_opened_at`` 时补上一列。

    ``create_all`` 不会改已经存在的表。切换列表要按最近打开排序，缺列时查询会失败。
    """
    from sqlalchemy import inspect, text

    inspector = inspect(engine)
    if not inspector.has_table("workspace"):
        return
    names = {column["name"] for column in inspector.get_columns("workspace")}
    if "last_opened_at" in names:
        return
    with engine.begin() as connection:
        connection.execute(text("ALTER TABLE workspace ADD COLUMN last_opened_at DATETIME"))


def init_catalog_db(workspace_root: Path, *, root_folder_name: str = "根目录") -> str:
    """
    初始化工作空间 catalog，并创建虚拟根文件夹节点。

    Returns:
        根节点 id（固定为 ``root``）。
    """
    from fx.domain.types import NodeKind
    from fx.persistence.tables import VfsNodeRow

    eng = catalog_engine(workspace_root)
    try:
        SQLModel.metadata.create_all(eng, tables=[VfsNodeRow.__table__])
        root_id = "root"
        with Session(eng) as session:
            existing = session.get(VfsNodeRow, root_id)
            if existing is None:
                session.add(
                    VfsNodeRow(
                        id=root_id,
                        parent_id=None,
                        name=root_folder_name,
                        kind=NodeKind.FOLDER.value,
                        order_index=0,
                        storage_key=None,
                        mime_type="inode/directory",
                        size_bytes=None,
                        extra={},
                    )
                )
                session.commit()
        return root_id
    finally:
        eng.dispose()
