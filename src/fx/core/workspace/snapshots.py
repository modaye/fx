"""工作区文件的只读快照。

## 为什么需要它

同一份 ``date.xlsx`` 常被多个页签同时读：表格页、CAD 面板、批量生成、地图导出。
每次都 ``read_file_bytes`` 再各自解析，等于把同一份 11MB 反复读盘、反复解析。

快照按 ``(node_id, generation)`` 缓存最近几代字节。代次没变时直接复用；
代次变了才重新读。工作线程拿到的是不可变 ``bytes``，不碰 SQLAlchemy 会话，
因此不存在跨线程使用同一个 Session 的问题。

## 边界

快照只是“某一代的内容”，不代替落盘。写路径仍然直接走 VFS。
"""

from __future__ import annotations

import threading
from collections import OrderedDict
from collections.abc import Callable

__all__ = ["WorkspaceSnapshots"]

#: 最多保留几份快照。大文件多时保留太多会占内存。
_MAX_SNAPSHOTS = 6


class WorkspaceSnapshots:
    """
    按节点缓存最近读到的内容。

    用法：主线程先取好快照再交给工作线程，线程只读 ``bytes``。
    """

    def __init__(self, *, max_items: int = _MAX_SNAPSHOTS) -> None:
        self._lock = threading.Lock()
        self._items: OrderedDict[str, tuple[int, bytes]] = OrderedDict()
        self._max = max(1, max_items)

    def get(self, node_id: str, generation: int) -> bytes | None:
        """取该代次的内容；没有或代次不符时返回 ``None``。"""
        with self._lock:
            entry = self._items.get(node_id)
            if entry is None or entry[0] != generation:
                return None
            self._items.move_to_end(node_id)
            return entry[1]

    def put(self, node_id: str, generation: int, data: bytes) -> bytes:
        """记下这一代内容并原样返回，便于链式使用。"""
        with self._lock:
            self._items[node_id] = (generation, data)
            self._items.move_to_end(node_id)
            while len(self._items) > self._max:
                self._items.popitem(last=False)
        return data

    def load(
        self,
        node_id: str,
        generation: int,
        reader: Callable[[], bytes],
    ) -> bytes:
        """命中就复用，未命中才调用 ``reader`` 读盘并记住。"""
        cached = self.get(node_id, generation)
        if cached is not None:
            return cached
        data = reader()
        return self.put(node_id, generation, data)

    def forget(self, node_id: str) -> None:
        """节点被删除或改写后丢掉它的快照。"""
        with self._lock:
            self._items.pop(node_id, None)

    def clear(self) -> None:
        """切换或关闭工作区时清空。"""
        with self._lock:
            self._items.clear()
