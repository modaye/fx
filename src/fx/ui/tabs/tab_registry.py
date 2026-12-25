"""
特殊文件 Tab 注册：按扩展名 / MIME 决定用内置预览还是走系统打开。

普通文件在未命中任何提供者时由主窗口调用 :mod:`fx.ui.system_open`。
"""

from __future__ import annotations

from abc import ABC, abstractmethod
from collections.abc import Callable
from dataclasses import dataclass

from PySide6.QtWidgets import QWidget

from fx.domain.dtos import NodeDTO
from fx.core.vfs.service import VirtualFsService
from fx.presentation.ports.host import HostShell


@dataclass(frozen=True, slots=True)
class TabOpenContext:
    """打开 Tab 时的注入上下文（虚拟节点 + 主窗口宿主契约）。"""

    node_id: str
    node: NodeDTO
    vfs: VirtualFsService
    host: HostShell


class SpecialTabProvider(ABC):
    """
    为特定类型文件提供内置预览 Tab。

    ``priority`` 越大越优先；首个 ``applies_to`` 为 True 的提供者生效。
    """

    @property
    def priority(self) -> int:
        return 0

    @abstractmethod
    def applies_to(self, ctx: TabOpenContext) -> bool:
        """当前节点是否应由本提供者打开。"""

    @abstractmethod
    def create_tab(self, ctx: TabOpenContext) -> QWidget:
        """构造 Tab 内容控件；勿在此重复调用 ``show``。"""


class SpecialTabRegistry:
    """聚合若干 :class:`SpecialTabProvider` 并按优先级解析。"""

    def __init__(self) -> None:
        self._providers: list[SpecialTabProvider] = []

    def register(self, provider: SpecialTabProvider) -> None:
        self._providers.append(provider)
        self._providers.sort(key=lambda p: p.priority, reverse=True)

    def resolve(self, ctx: TabOpenContext) -> SpecialTabProvider | None:
        for p in self._providers:
            if p.applies_to(ctx):
                return p
        return None


def _suffix(name: str) -> str:
    lower = name.lower()
    if "." not in lower:
        return ""
    return lower[lower.rindex(".") :]


def build_mime_extension_predicate(
    extensions: frozenset[str],
    mimes: frozenset[str],
) -> Callable[[TabOpenContext], bool]:
    """生成 ``(ext 或 mime 命中)`` 的判定函数。"""

    ext_set = {e.lower() if e.startswith(".") else f".{e.lower()}" for e in extensions}

    def _check(ctx: TabOpenContext) -> bool:
        if not ctx.node.is_file:
            return False
        if ctx.node.mime_type and ctx.node.mime_type.lower().strip() in mimes:
            return True
        return _suffix(ctx.node.name) in ext_set

    return _check


__all__ = [
    "SpecialTabProvider",
    "SpecialTabRegistry",
    "TabOpenContext",
    "build_mime_extension_predicate",
]
