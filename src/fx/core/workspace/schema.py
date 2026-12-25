"""工作区 catalog 的 schema 版本。

``PRAGMA user_version`` 记录当前库版本。打开和初始化都可以重复执行：
旧库会被标成当前版本，高于程序支持的版本则拒绝打开。
"""

from __future__ import annotations

from sqlalchemy import text
from sqlalchemy.engine import Engine

CATALOG_SCHEMA_VERSION = 1
"""当前程序支持的 catalog schema 版本。"""


class CatalogSchemaError(RuntimeError):
    """catalog 版本高于当前程序。"""


def read_catalog_schema_version(engine: Engine) -> int:
    """读取 catalog 的 ``user_version``。"""
    with engine.connect() as connection:
        value = connection.execute(text("PRAGMA user_version")).scalar()
    return int(value or 0)


def ensure_catalog_schema(engine: Engine) -> int:
    """把 catalog 标成当前版本。已是当前版本时不再改写。

    Returns:
        标记后的版本号。
    """
    current = read_catalog_schema_version(engine)
    if current > CATALOG_SCHEMA_VERSION:
        raise CatalogSchemaError(
            f"工作区 schema 版本 {current} 高于当前程序支持的 {CATALOG_SCHEMA_VERSION}"
        )
    if current < CATALOG_SCHEMA_VERSION:
        with engine.begin() as connection:
            connection.execute(text(f"PRAGMA user_version = {int(CATALOG_SCHEMA_VERSION)}"))
    return CATALOG_SCHEMA_VERSION
