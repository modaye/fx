"""跨越封网面板的公开装配入口。

CAD 页通过这里创建面板，不直接依赖面板实现类。
"""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

from fx.core.vfs.service import VirtualFsService
from fx.features.crossing_net.application.api import CrossingSceneContext
from fx.features.crossing_net.presentation.panel import CrossingNetPanel


def create_crossing_net_panel(
    vfs: VirtualFsService,
    context: CrossingSceneContext,
    *,
    get_canvas: Callable[[], Any],
    get_document: Callable[[], Any],
    parent: Any | None = None,
) -> CrossingNetPanel:
    """创建挂在 CAD 页右侧的跨越封网面板。"""
    return CrossingNetPanel(
        vfs,
        context,
        get_canvas=get_canvas,
        get_document=get_document,
        parent=parent,
    )


__all__ = ["create_crossing_net_panel"]
