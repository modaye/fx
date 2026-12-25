"""工作区 catalog schema 版本。"""

from __future__ import annotations

from pathlib import Path

import pytest
from sqlalchemy import text

from fx.core.workspace.catalog import WorkspaceCatalog
from fx.core.workspace.schema import (
    CATALOG_SCHEMA_VERSION,
    CatalogSchemaError,
    ensure_catalog_schema,
    read_catalog_schema_version,
)
from fx.persistence.session import catalog_engine, init_catalog_db


def test_init_catalog_stamps_schema_version(tmp_path: Path) -> None:
    root = tmp_path / "workspace"
    root.mkdir()
    (root / "data").mkdir()
    init_catalog_db(root)
    engine = catalog_engine(root)
    try:
        assert read_catalog_schema_version(engine) == CATALOG_SCHEMA_VERSION
        assert ensure_catalog_schema(engine) == CATALOG_SCHEMA_VERSION
        assert read_catalog_schema_version(engine) == CATALOG_SCHEMA_VERSION
    finally:
        engine.dispose()


def test_opening_catalog_stamps_legacy_database(tmp_path: Path) -> None:
    root = tmp_path / "workspace"
    root.mkdir()
    (root / "data").mkdir()
    init_catalog_db(root)
    engine = catalog_engine(root)
    try:
        with engine.begin() as connection:
            connection.execute(text("PRAGMA user_version = 0"))
    finally:
        engine.dispose()
    catalog = WorkspaceCatalog(root)
    try:
        assert read_catalog_schema_version(catalog._engine) == CATALOG_SCHEMA_VERSION
    finally:
        catalog.close()


def test_newer_schema_is_rejected(tmp_path: Path) -> None:
    root = tmp_path / "workspace"
    root.mkdir()
    (root / "data").mkdir()
    init_catalog_db(root)
    engine = catalog_engine(root)
    try:
        with engine.begin() as connection:
            connection.execute(text(f"PRAGMA user_version = {CATALOG_SCHEMA_VERSION + 1}"))
    finally:
        engine.dispose()
    with pytest.raises(CatalogSchemaError, match="高于当前程序"):
        WorkspaceCatalog(root)
