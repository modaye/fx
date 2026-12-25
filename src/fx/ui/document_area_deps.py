"""内容区控制器的装配依赖。

单独成模块，避免「打开 Tab」与「关闭/刷新 Tab」两处协作者互相导入形成环。
"""

from __future__ import annotations

from dataclasses import dataclass

from fx.core.workspace.session import WorkspaceSession
from fx.ui.action_registry import ActionRegistry
from fx.ui.components.status_bar import AppStatusBar
from fx.ui.file_icon_registry import FileIconRegistry
from fx.ui.generation_task_center import GenerationTaskCenter
from fx.presentation.ports.host import HostShell
from fx.ui.signals import AppSignals
from fx.ui.tabs import SpecialTabRegistry

__all__ = ["DocumentAreaDeps"]


@dataclass(frozen=True, slots=True)
class DocumentAreaDeps:
    """内容区控制器需要的装配依赖。"""

    host: HostShell
    workspace: WorkspaceSession
    status_bar: AppStatusBar
    signals: AppSignals
    file_icons: FileIconRegistry
    action_registry: ActionRegistry
    special_tabs: SpecialTabRegistry
    task_center: GenerationTaskCenter
