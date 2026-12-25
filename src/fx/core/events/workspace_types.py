"""工作区变更事件：类型、来源与主题。

这一层只描述“发生了什么”，不依赖 Qt。界面投递由 Qt Adapter 负责。
"""

from __future__ import annotations

from collections.abc import Iterator
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass
from enum import StrEnum

__all__ = [
    "NodeContentChanged",
    "NodeMetaChanged",
    "NodeStructureChanged",
    "Origin",
    "Topic",
    "current_origin",
    "origin",
]


class Topic(StrEnum):
    """事件主题。订阅方按主题声明自己关心哪一类变化。"""

    CONTENT = "content"
    """文件字节变了。"""

    META = "meta"
    """``extra``、图标、校验状态这类元数据变了。"""

    STRUCTURE = "structure"
    """创建、改名、移动、删除。"""


class Origin(StrEnum):
    """一次变更的来源。订阅方据此忽略自己刚写下的内容。"""

    USER = "user"
    EXTERNAL_EXCEL = "external_excel"
    CAD_PICK = "cad_pick"
    GOAL_SEEK = "goal_seek"
    TEXT_SAVE = "text_save"
    MAP_ANNOTATION = "map_annotation"
    BATCH_GENERATE = "batch_generate"
    IMPORT = "import"


@dataclass(frozen=True, slots=True)
class NodeContentChanged:
    """某个文件的字节变了。``generation`` 是该节点本次变更的序号。"""

    node_id: str
    generation: int
    origin: Origin

    @property
    def topic(self) -> Topic:
        return Topic.CONTENT

    @property
    def event_name(self) -> str:
        return "NodeContentChanged"


@dataclass(frozen=True, slots=True)
class NodeMetaChanged:
    """某个节点的元数据变了。``keys`` 为空表示整份元数据都当作变了。"""

    node_id: str
    keys: frozenset[str]
    origin: Origin

    @property
    def topic(self) -> Topic:
        return Topic.META

    @property
    def event_name(self) -> str:
        return "NodeMetaChanged"


@dataclass(frozen=True, slots=True)
class NodeStructureChanged:
    """节点增删改移。带受影响的父节点，树可以只刷新这些行。"""

    parent_ids: frozenset[str]
    node_ids: frozenset[str]
    kind: str
    origin: Origin

    @property
    def topic(self) -> Topic:
        return Topic.STRUCTURE

    @property
    def event_name(self) -> str:
        return "NodeStructureChanged"


_ORIGIN: ContextVar[Origin] = ContextVar("fx_workspace_origin", default=Origin.USER)


def current_origin() -> Origin:
    """当前写入来源。未显式设置时按用户操作处理。"""
    return _ORIGIN.get()


@contextmanager
def origin(value: Origin) -> Iterator[None]:
    """
    标记这一段写入的来源，不必把它穿透每一层函数签名。

    ``contextvars`` 在同一线程内跨调用继承，因此写入方只需包住真正落库的那一句。
    """
    token = _ORIGIN.set(value)
    try:
        yield
    finally:
        _ORIGIN.reset(token)
