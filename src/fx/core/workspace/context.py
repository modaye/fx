"""工作区上下文：任务绑定启动时的身份，而不是运行中再查“当前工作区”。"""

from __future__ import annotations

from dataclasses import dataclass
from enum import StrEnum
from pathlib import Path


class WorkspaceState(StrEnum):
    """工作区会话状态。"""

    CLOSED = "closed"
    OPENING = "opening"
    OPEN = "open"
    QUIESCING = "quiescing"
    DRAINING = "draining"


@dataclass(frozen=True, slots=True)
class WorkspaceContext:
    """一次打开的工作区身份。

    ``generation`` 在每次成功打开时递增。同一 ``workspace_id`` 再次打开后，
    旧任务不得继续写入新会话。
    """

    workspace_id: str
    generation: int
    root_path: Path

    def matches(self, workspace_id: str, generation: int) -> bool:
        """判断给定身份是否仍指向这一次打开。"""
        return self.workspace_id == workspace_id and self.generation == generation
