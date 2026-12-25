"""Feature 装配用的 Port 容器。

Application 只通过本容器取 Port 实现，不直接导入 Infrastructure。
各 Feature 的 ``composition`` 模块在首次取用时把 Adapter 绑进容器。
"""

from __future__ import annotations

from collections.abc import Callable
from typing import TypeVar

T = TypeVar("T")


class PortContainer:
    """按 Port 类型保存实现，首次访问时执行装配函数。"""

    def __init__(self, wire: Callable[[PortContainer], None]) -> None:
        """
        Args:
            wire: 把默认 Adapter 绑进本容器的装配函数。
        """
        self._wire = wire
        self._items: dict[type[object], object] = {}
        self._ready = False

    def bind(self, port_type: type[T], implementation: T) -> None:
        """登记某个 Port 的实现。后写覆盖先写，便于测试替换。"""
        self._items[port_type] = implementation

    def get(self, port_type: type[T]) -> T:
        """取出已绑定的 Port 实现；尚未装配时先执行装配。"""
        self.ensure()
        try:
            implementation = self._items[port_type]
        except KeyError as exc:
            raise LookupError(f"Port 尚未装配: {port_type!r}") from exc
        return implementation  # type: ignore[return-value]

    def ensure(self) -> None:
        """确保默认 Adapter 已经绑定。可重复调用。"""
        if self._ready:
            return
        self._wire(self)
        self._ready = True

    def reset_for_tests(self) -> None:
        """清空绑定并允许再次装配。只给测试用。"""
        self._items.clear()
        self._ready = False
