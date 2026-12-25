"""外部编辑的稳定类型与提示文案。

提交结果、打开结果和状态栏超时不依赖 Qt，界面与 Qt Adapter 共用。
"""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import Literal

# 成功提示要留到用户回到数据表点生成时还能看见；进行中的提示短一些，成功后会被盖掉。
SYNC_SAVED_TIMEOUT_MS = 20_000
SYNC_PENDING_TIMEOUT_MS = 12_000

RegisteredCopyOutcome = Literal["created", "focused", "refreshed", "stale_locked"]
"""打开临时副本的结果：新建、聚焦原文件、已换成工作区字节、文件被锁仍是旧内容。"""

RegisteredRefreshOutcome = Literal["absent", "unchanged", "refreshed", "pending", "locked"]
"""把工作区字节写回已登记副本的结果。``pending`` 表示外部修改还没同步，不能覆盖。"""


@dataclass(frozen=True, slots=True)
class RegisteredCopyOpen:
    """一次外部打开：临时路径，以及这次是新建、聚焦、刷新还是因锁定未能刷新。"""

    path: Path
    outcome: RegisteredCopyOutcome


def format_external_copy_notice(locked: list[str], pending: list[str]) -> str:
    """生成结束后，外部窗口没换成新内容时给用户的说明。没有这种情况则返回空串。"""
    parts: list[str] = []
    if locked:
        names = "、".join(f"「{name}」" for name in locked)
        parts.append(f"{names}工作区已是新内容，外部窗口仍是上一份。请关闭后再打开。")
    if pending:
        names = "、".join(f"「{name}」" for name in pending)
        parts.append(f"{names}外部还有未同步的修改，没有用生成结果覆盖外部窗口。")
    return "\n".join(parts)


@dataclass(frozen=True)
class ExternalEditCommit:
    """一次已经写入工作区的外部保存。

    ``generation`` 按节点单调递增。界面只采用当前这一代，旧的加载结果必须丢掉。
    ``data`` 就是写入工作区的字节，预览不必再读一遍文件。
    """

    node_id: str
    generation: int
    data: bytes


__all__ = [
    "ExternalEditCommit",
    "RegisteredCopyOpen",
    "RegisteredCopyOutcome",
    "RegisteredRefreshOutcome",
    "SYNC_PENDING_TIMEOUT_MS",
    "SYNC_SAVED_TIMEOUT_MS",
    "format_external_copy_notice",
]
