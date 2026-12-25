"""按节点的内容代次。

代次必须由整个工作区共享：``WorkspaceCatalog.vfs()`` 每次都新建一个
``VirtualFsService``，若代次挂在实例上，A 页签写出的代次 B 页签看不到，
“同一代次只投递一次”的去重规则会立刻失效。
"""

from __future__ import annotations

import threading

__all__ = ["ContentVersions"]


class ContentVersions:
    """节点 id → 内容代次。只增不减，删除节点时忘记它。"""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._values: dict[str, int] = {}

    def current(self, node_id: str) -> int:
        """当前代次。从未写过时为 0。"""
        with self._lock:
            return self._values.get(node_id, 0)

    def bump(self, node_id: str) -> int:
        """把该节点推进一代并返回新代次。线程安全，可在工作线程调用。"""
        with self._lock:
            value = self._values.get(node_id, 0) + 1
            self._values[node_id] = value
            return value

    def forget(self, node_id: str) -> None:
        """节点被删除后丢掉它的代次，避免 id 复用时代次串味。"""
        with self._lock:
            self._values.pop(node_id, None)

    def reset(self) -> None:
        """切换或关闭工作区时清空。"""
        with self._lock:
            self._values.clear()
