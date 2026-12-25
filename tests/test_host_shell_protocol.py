"""主窗口必须满足 Tab / ActionProvider 声明的宿主契约。

``HostShell`` 用 Protocol 描述窗口能力；本测试逐个成员检查实现是否还在，
把「方法改名后功能在运行期静默失效」变成测试期失败。
"""

from __future__ import annotations

from pathlib import Path

from fx.core.workspace.registry import AppPaths, WorkspaceRegistryService
from fx.presentation.ports.host import HostShell
from fx.ui.main_window import MainWindow


def test_main_window_implements_every_host_shell_member(tmp_path: Path, qapp) -> None:  # noqa: ARG001
    app_paths = AppPaths(tmp_path / "appdata")
    registry = WorkspaceRegistryService(app_paths)
    window = MainWindow(app_paths, registry.ensure_active_workspace("契约空间"))
    try:
        missing = sorted(name for name in HostShell.__protocol_attrs__ if not hasattr(window, name))
        assert missing == []
    finally:
        window.workspace.close()
        window.deleteLater()
