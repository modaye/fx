"""工作空间注册表与进程内会话：服务自持数据库会话，UI 只需 id 与 catalog。"""

from __future__ import annotations

import json
from collections.abc import Iterator
from pathlib import Path

import pytest

from fx.persistence.session import registry_engine
from fx.core.workspace.registry import AppPaths, WorkspaceRegistryService
from fx.core.workspace.session import WorkspaceSession, WorkspaceSessionError


@pytest.fixture
def registry(tmp_path: Path) -> Iterator[WorkspaceRegistryService]:
    app_paths = AppPaths(tmp_path / "appdata")
    service = WorkspaceRegistryService(app_paths)
    service.ensure_schema()
    try:
        yield service
    finally:
        registry_engine(app_paths.app_data_dir).dispose()


def test_create_list_get_and_delete(registry: WorkspaceRegistryService) -> None:
    created = registry.create_workspace("演示空间")
    assert created.name == "演示空间"
    assert (Path(created.root_path) / "catalog.db").is_file()

    assert [w.id for w in registry.list_workspaces()] == [created.id]
    assert registry.get(created.id) == created
    assert registry.get("no-such-id") is None

    root = registry.delete_workspace(created.id)
    assert root is not None and root == Path(created.root_path)
    assert registry.list_workspaces() == []
    assert registry.delete_workspace(created.id) is None


def test_ensure_active_workspace_reuses_active_then_falls_back(registry: WorkspaceRegistryService) -> None:
    first = registry.ensure_active_workspace("默认空间")
    assert registry.load_active_workspace_id() == first
    assert registry.ensure_active_workspace("默认空间") == first

    second = registry.create_workspace("另一个").id
    registry.save_active_workspace_id(second)
    assert registry.ensure_active_workspace("默认空间") == second

    # 活动标记指向已删除的工作空间时，回落到注册表中的第一个。
    root = registry.delete_workspace(second)
    assert root is not None
    assert registry.ensure_active_workspace("默认空间") == first


def test_save_active_workspace_id_writes_complete_json(registry: WorkspaceRegistryService) -> None:
    """写入活动标记后，文件必须是可解析的完整 JSON。"""
    created = registry.create_workspace("标记空间")
    registry.save_active_workspace_id(created.id)
    marker = registry._app_paths.active_marker
    payload = json.loads(marker.read_text(encoding="utf-8"))
    assert payload["workspace_id"] == created.id
    assert registry.load_active_workspace_id() == created.id


def test_corrupt_active_marker_falls_back_to_existing_workspace(
    registry: WorkspaceRegistryService,
) -> None:
    """活动标记写到一半损坏时，启动仍应选出仍存在的工作区并重写标记。"""
    first = registry.ensure_active_workspace("默认空间")
    marker = registry._app_paths.active_marker
    marker.write_text('{"workspace_id":', encoding="utf-8")
    chosen = registry.ensure_active_workspace("默认空间")
    assert chosen == first
    restored = json.loads(marker.read_text(encoding="utf-8"))
    assert restored["workspace_id"] == first
    assert registry.load_active_workspace_id() == first


def test_open_records_last_activity(registry: WorkspaceRegistryService) -> None:
    session = WorkspaceSession(registry)
    created = registry.create_workspace("刚创建")
    assert created.last_opened_at == created.created_at

    session.open(created.id)
    opened = registry.get(created.id)
    assert opened is not None
    assert opened.last_opened_at is not None


def test_existing_registry_gains_last_opened_column(tmp_path: Path) -> None:
    """升级前的注册表没有最近打开列，打开列表前要补上。"""
    from sqlalchemy import inspect, text

    app_paths = AppPaths(tmp_path / "legacy")
    engine = registry_engine(app_paths.app_data_dir)
    with engine.begin() as connection:
        connection.execute(
            text(
                "CREATE TABLE workspace ("
                "id VARCHAR PRIMARY KEY, name VARCHAR, root_path VARCHAR, created_at DATETIME)"
            )
        )
    service = WorkspaceRegistryService(app_paths)
    service.ensure_schema()
    columns = {column["name"] for column in inspect(engine).get_columns("workspace")}
    assert "last_opened_at" in columns
    assert service.list_workspaces() == []


def test_session_open_binds_catalog_and_closes_previous(registry: WorkspaceRegistryService) -> None:
    session = WorkspaceSession(registry)
    with pytest.raises(WorkspaceSessionError):
        session.require_catalog()

    a = registry.create_workspace("A")
    b = registry.create_workspace("B")

    catalog_a = session.open(a.id)
    assert session.workspace_id == a.id
    assert session.workspace_root == catalog_a.workspace_root
    opened = session.summary()
    assert opened is not None
    assert opened.id == a.id
    assert opened.name == a.name
    assert opened.last_opened_at is not None
    assert session.vfs() is not None

    session.close()
    catalog_b = session.open(b.id)
    assert session.catalog is catalog_b
    # 再次打开前必须先关闭上一个 catalog。
    assert catalog_b.workspace_root == Path(b.root_path).resolve()

    session.close()
    assert session.catalog is None
    assert session.workspace_id is None
    assert session.vfs() is None
    assert session.summary() is None


def test_session_open_unknown_workspace_raises(registry: WorkspaceRegistryService) -> None:
    session = WorkspaceSession(registry)
    with pytest.raises(WorkspaceSessionError, match="不存在"):
        session.open("missing-id")
