"""主窗口装配冒烟测试：工作空间经 WorkspaceSession 打开，菜单动作走控制器。"""

from __future__ import annotations

from pathlib import Path

from fx.services.workspace_registry import AppPaths, WorkspaceRegistryService
from fx.ui.main_window import MainWindow


def test_main_window_opens_workspace_through_session(tmp_path: Path, qapp) -> None:  # noqa: ARG001
    app_paths = AppPaths(tmp_path / "appdata")
    registry = WorkspaceRegistryService(app_paths)
    workspace_id = registry.ensure_active_workspace("冒烟空间")

    window = MainWindow(app_paths, workspace_id)
    try:
        catalog = window.workspace_catalog()
        assert catalog is not None
        assert catalog.workspace_root == Path(registry.get(workspace_id).root_path).resolve()
        assert window.workspace.workspace_id == workspace_id
        assert window.vfs_tree_model() is not None
        assert window.generation_task_center.records_newest_first() == []
    finally:
        window.workspace.close()
        window.deleteLater()
