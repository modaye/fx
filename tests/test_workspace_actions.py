"""工作空间动作控制器：删除流程必须先关会话再删磁盘（Windows 下 SQLite 文件锁）。"""

from __future__ import annotations

from pathlib import Path

import pytest
from PySide6.QtWidgets import QMessageBox, QWidget

from fx.services.workspace_catalog import WorkspaceCatalog
from fx.services.workspace_registry import AppPaths, WorkspaceRegistryService
from fx.services.workspace_session import WorkspaceSession
from fx.ui.workspace_actions import WorkspaceActions


@pytest.fixture
def actions_env(
    tmp_path: Path,
    qapp,  # noqa: ARG001
) -> tuple[WorkspaceActions, WorkspaceRegistryService, WorkspaceSession, list[str], list[str]]:
    app_paths = AppPaths(tmp_path / "appdata")
    registry = WorkspaceRegistryService(app_paths)
    session = WorkspaceSession(registry)
    opened: list[str] = []
    notices: list[str] = []
    actions = WorkspaceActions(
        parent=QWidget(),
        app_paths=app_paths,
        registry=registry,
        session=session,
        open_workspace=opened.append,
        notify=lambda message, _timeout: notices.append(message),
    )
    return actions, registry, session, opened, notices


def test_delete_current_workspace_closes_catalog_before_removing_files(
    actions_env,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    actions, registry, session, opened, _notices = actions_env
    workspace_id = registry.ensure_active_workspace("待删除")
    catalog = session.open(workspace_id)
    root = Path(catalog.workspace_root)
    (root / "data").mkdir(parents=True, exist_ok=True)

    closed: list[Path] = []
    real_close = WorkspaceCatalog.close

    def spy_close(self: WorkspaceCatalog) -> None:
        closed.append(self.workspace_root)
        real_close(self)

    monkeypatch.setattr(WorkspaceCatalog, "close", spy_close)
    monkeypatch.setattr(QMessageBox, "question", staticmethod(lambda *_a, **_k: QMessageBox.StandardButton.Yes))

    actions.delete_current_workspace()

    assert closed == [root]
    assert not root.exists()
    assert session.catalog is None
    # 注册表清空后自动补一个默认工作空间并切换过去。
    assert len(opened) == 1
    assert registry.get(opened[0]) is not None
    assert registry.get(workspace_id) is None


def test_delete_current_workspace_requires_open_session(actions_env) -> None:
    actions, _registry, _session, opened, notices = actions_env
    actions.delete_current_workspace()
    assert opened == []
    assert notices == ["请先打开工作空间"]
