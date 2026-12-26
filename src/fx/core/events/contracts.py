"""应用事件：不可变事实，不依赖 Qt。"""

from __future__ import annotations

import logging
from collections.abc import Callable
from dataclasses import dataclass
from typing import Protocol

logger = logging.getLogger(__name__)


class ApplicationEvent(Protocol):
    """已经发生的事实。事件名描述结果，不描述界面命令。"""

    @property
    def event_name(self) -> str:
        """稳定事件名，例如 ``NodeContentChanged``。"""


@dataclass(frozen=True, slots=True)
class NodeContentChangedEvent:
    """节点字节已经提交。"""

    node_id: str
    generation: int
    origin: str

    @property
    def event_name(self) -> str:
        return "NodeContentChanged"


class InProcessEventBus:
    """进程内同步发布。订阅方自己决定是否投递到界面线程。"""

    def __init__(self) -> None:
        self._subscribers: list[Callable[[ApplicationEvent], None]] = []

    def subscribe(self, handler: Callable[[ApplicationEvent], None]) -> None:
        self._subscribers.append(handler)

    def publish(self, event: ApplicationEvent) -> None:
        """按订阅顺序通知。单个订阅方失败不影响其他订阅方。"""
        for handler in list(self._subscribers):
            try:
                handler(event)
            except Exception:  # noqa: BLE001
                logger.exception("事件订阅方处理失败: %s", getattr(handler, "__name__", handler))
