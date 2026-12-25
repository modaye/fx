"""活跃任务登记表与切工作区屏障。"""

from __future__ import annotations

from pathlib import Path

from fx.core.workspace.registry import AppPaths, WorkspaceRegistryService
from fx.presentation.adapters.qt_task_runtime import BackgroundTaskBoard
from fx.ui.main_window import MainWindow


def test_snapshot_lists_only_running_tasks() -> None:
    board = BackgroundTaskBoard()
    running = {"import": True, "scan": False}
    board.track(
        "import",
        name="导入本地文件",
        cancellable=True,
        workspace_bound=True,
        running=lambda: running["import"],
    )
    board.track(
        "scan",
        name="证件有效期扫描",
        cancellable=True,
        workspace_bound=False,
        running=lambda: running["scan"],
    )

    names = {task.name for task in board.snapshot()}
    assert names == {"导入本地文件"}
    assert [task.name for task in board.workspace_tasks()] == ["导入本地文件"]

    board.untrack("import")
    assert board.snapshot() == ()


def test_workspace_switch_blocked_by_registered_task(tmp_path: Path, qapp, monkeypatch) -> None:  # noqa: ARG001
    app_paths = AppPaths(tmp_path / "appdata")
    registry = WorkspaceRegistryService(app_paths)
    first = registry.ensure_active_workspace("空间甲")
    second = registry.create_workspace("空间乙")

    window = MainWindow(app_paths, first)
    shown: list[str] = []
    monkeypatch.setattr(
        "fx.ui.main_window.QMessageBox.information",
        lambda *_args, **_kwargs: shown.append(str(_args[2]) if len(_args) > 2 else ""),
    )
    try:
        flag = {"running": True}
        window.background_tasks.track(
            "batch-docx-test",
            name="批量生成",
            cancellable=True,
            workspace_bound=True,
            running=lambda: flag["running"],
        )
        window._open_workspace(second.id)  # noqa: SLF001
        assert window.workspace.workspace_id == first
        assert shown and "批量生成" in shown[0]

        flag["running"] = False
        window._open_workspace(second.id)  # noqa: SLF001
        assert window.workspace.workspace_id == second.id
    finally:
        window.workspace.close()
        window.deleteLater()
