"""工作区 catalog 的 schema 版本。

``PRAGMA user_version`` 记录当前库版本。打开和初始化都可以重复执行：
按版本逐步跑迁移，高于程序支持的版本则拒绝打开。
"""

from __future__ import annotations

from collections.abc import Callable

from sqlalchemy import inspect, text
from sqlalchemy.engine import Engine
from sqlmodel import SQLModel

CATALOG_SCHEMA_VERSION = 1
"""当前程序支持的 catalog schema 版本。"""


class CatalogSchemaError(RuntimeError):
    """catalog 版本高于当前程序。"""


def read_catalog_schema_version(engine: Engine) -> int:
    """读取 catalog 的 ``user_version``。"""
    with engine.connect() as connection:
        value = connection.execute(text("PRAGMA user_version")).scalar()
    return int(value or 0)


def _set_catalog_schema_version(engine: Engine, version: int) -> None:
    with engine.begin() as connection:
        connection.execute(text(f"PRAGMA user_version = {int(version)}"))


def _migrate_to_1(engine: Engine) -> None:
    """
    版本 1：保证 ``vfs_node`` 与 ``task_record`` 可用。

    ``create_all`` 不会改已有表；老任务表缺本机路径列时再补上。
    """
    from fx.persistence.tables import TaskRecordRow, VfsNodeRow

    SQLModel.metadata.create_all(engine, tables=[VfsNodeRow.__table__, TaskRecordRow.__table__])
    try:
        columns = {column["name"] for column in inspect(engine).get_columns("task_record")}
    except Exception:  # noqa: BLE001
        return
    if "output_local_paths" in columns:
        return
    with engine.begin() as connection:
        connection.execute(text("ALTER TABLE task_record ADD COLUMN output_local_paths TEXT"))


_MIGRATIONS: dict[int, Callable[[Engine], None]] = {
    1: _migrate_to_1,
}
"""目标版本 → 迁到该版本的步骤。必须从 1 连续编号。"""


def ensure_catalog_schema(engine: Engine) -> int:
    """把 catalog 迁到当前版本。已是当前版本时仍再跑一遍当前步骤，保证表齐全。

    Returns:
        迁移后的版本号。
    """
    current = read_catalog_schema_version(engine)
    if current > CATALOG_SCHEMA_VERSION:
        raise CatalogSchemaError(
            f"工作区 schema 版本 {current} 高于当前程序支持的 {CATALOG_SCHEMA_VERSION}"
        )
    while current < CATALOG_SCHEMA_VERSION:
        target = current + 1
        migrate = _MIGRATIONS.get(target)
        if migrate is None:
            raise CatalogSchemaError(f"缺少迁到 schema 版本 {target} 的步骤")
        migrate(engine)
        _set_catalog_schema_version(engine, target)
        current = target
    # 已是当前版本的旧库也可能缺后来补上的表或列，当前步骤必须可重复执行。
    current_step = _MIGRATIONS.get(CATALOG_SCHEMA_VERSION)
    if current_step is not None:
        current_step(engine)
    return CATALOG_SCHEMA_VERSION
