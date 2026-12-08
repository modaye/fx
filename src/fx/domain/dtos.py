"""虚拟文件树节点 DTO：供仓储与 UI 共享，不依赖 SQLModel 运行时类型。"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from typing import Any

from fx.domain.types import NodeKind


@dataclass(frozen=True, slots=True)
class NodeDTO:
    """VFS 节点只读视图（由 :class:`~fx.persistence.repository.NodeRepository` 从行映射而来）。"""

    id: str
    parent_id: str | None
    name: str
    kind: NodeKind
    order_index: int
    storage_key: str | None
    mime_type: str | None
    size_bytes: int | None
    extra: dict[str, Any]
    created_at: datetime
    updated_at: datetime

    @property
    def is_folder(self) -> bool:
        return self.kind == NodeKind.FOLDER

    @property
    def is_file(self) -> bool:
        return self.kind == NodeKind.FILE


@dataclass(frozen=True, slots=True)
class WorkspaceSummaryDTO:
    """工作空间注册表行摘要（供欢迎页与切换对话框）。"""

    id: str
    name: str
    root_path: str
    created_at: datetime
    last_opened_at: datetime | None = None
    """最近一次打开时间。旧注册表没有这一列时为 ``None``，排序回落到创建时间。"""


__all__ = ["NodeDTO", "WorkspaceSummaryDTO"]
