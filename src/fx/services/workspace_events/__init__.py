"""工作区变更总线：唯一的发布点与唯一的订阅入口。

对外只暴露四样东西：事件类型、主题、来源、总线本身。
"""

from __future__ import annotations

from fx.presentation.adapters.qt_workspace_events import SubscriptionHandle, WorkspaceEvents
from fx.core.workspace.snapshots import WorkspaceSnapshots
from fx.core.events.workspace_types import (
    NodeContentChanged,
    NodeMetaChanged,
    NodeStructureChanged,
    Origin,
    Topic,
    current_origin,
    origin,
)
from fx.core.workspace.versions import ContentVersions

__all__ = [
    "ContentVersions",
    "NodeContentChanged",
    "NodeMetaChanged",
    "NodeStructureChanged",
    "Origin",
    "SubscriptionHandle",
    "Topic",
    "WorkspaceEvents",
    "WorkspaceSnapshots",
    "current_origin",
    "origin",
]
