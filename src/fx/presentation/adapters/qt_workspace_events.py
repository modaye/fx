"""工作区变更的 Qt 投递 Adapter。

事件类型本身不依赖 Qt，见 :mod:`fx.core.events.workspace_types`。
本模块只负责把已提交的事实排队投递到界面线程。
``QtWorkspaceEventAdapter`` 实现 :class:`~fx.core.events.publisher.EventPublisherPort`。

原模块说明：唯一的发布点与唯一的订阅入口。

## 为什么需要它

同一件“文件变了”此前被四处分别表达：`AppSignals.external_content_changed`、
外部编辑服务的 `committed`、树的 `notify_workbook_saved`、各页签自己调的刷新。
再加一条信号只会变成第五种表达。这里把“变了”收成一个事件，
订阅方只声明关心哪个节点，不再互相点名。

## 三条不变量

1. 同一 ``(订阅, 节点, 代次)`` 最多投递一次。重复刷新靠它消除，而不是靠时序判断。
2. ``ignore_origins`` 命中时该代次记为已投递但不调槽：订阅方已用别的路径处理过。
3. 投递一律异步、串行、在总线所属线程。订阅方不在写入调用栈里跑，因此不会重入。
"""

from __future__ import annotations

import itertools
import threading
import time
from collections.abc import Callable, Iterable
from dataclasses import dataclass, field

from loguru import logger
from PySide6.QtCore import QObject, Qt, QTimer, Signal

from fx.core.events.workspace_types import (
    NodeContentChanged,
    NodeMetaChanged,
    NodeStructureChanged,
    Origin,
    Topic,
)

__all__ = ["QtWorkspaceEventAdapter", "SubscriptionHandle"]

_DEFAULT_COALESCE_MS = 200
_DEFAULT_MAX_WAIT_MS = 800


def _qt_alive(obj: object | None) -> bool:
    """Qt 对象是否还活着。已销毁的 C++ 对象再调方法会直接 abort。"""
    if obj is None:
        return False
    try:
        from shiboken6 import isValid

        return bool(isValid(obj))
    except Exception:  # noqa: BLE001
        return True


def _stop_timer(timer: QTimer | None) -> None:
    """安全停表。计时器可能已随订阅方一起销毁。"""
    if not _qt_alive(timer):
        return
    try:
        timer.stop()  # type: ignore[union-attr]
    except RuntimeError:
        pass


@dataclass
class _Subscription:
    """一条订阅的运行状态。只在总线线程里读写，除 ``closed`` 外都由锁保护。"""

    key: int
    owner: QObject
    topics: frozenset[Topic]
    node_ids: frozenset[str] | None
    ignore_origins: frozenset[Origin]
    coalesce_ms: int
    max_wait_ms: int
    slot: Callable[[object], None]
    pending: dict[str, object] = field(default_factory=dict)
    delivered: dict[str, int] = field(default_factory=dict)
    timer: QTimer | None = None
    first_pending_at: float = 0.0
    closed: bool = False

    def wants(self, topic: Topic, node_id: str) -> bool:
        if topic not in self.topics:
            return False
        return self.node_ids is None or node_id in self.node_ids


class SubscriptionHandle:
    """订阅句柄。显式退订用；不调用也会在 owner 销毁时自动断开。"""

    def __init__(self, bus: QtWorkspaceEventAdapter, key: int) -> None:
        self._bus = bus
        self._key = key

    def close(self) -> None:
        """退订。可重复调用。"""
        self._bus.unsubscribe(self._key)


class QtWorkspaceEventAdapter(QObject):
    """
    工作区变更的 Qt 投递 Adapter。由主窗口持有一个，随工作区生命周期清理。

    实现 :class:`~fx.core.events.publisher.EventPublisherPort`：
    发布可以从任意线程调用；内部走一条私有信号，Qt 会把回调排队到总线线程，
    因此订阅方永远在界面线程里被调用。
    """

    _raised = Signal(object)
    """私有投递通道。外部不要连接它，统一用 :meth:`subscribe`。"""

    def __init__(
        self,
        parent: QObject | None = None,
        *,
        node_exists: Callable[[str], bool] | None = None,
    ) -> None:
        super().__init__(parent)
        self._lock = threading.RLock()
        self._subs: dict[int, _Subscription] = {}
        self._ids = itertools.count(1)
        self._node_exists = node_exists
        self._epoch = 0
        """工作区代次。``clear()`` 递增，已排队但属于旧工作区的事件直接丢弃。"""
        self._raised.connect(self._on_raised, Qt.ConnectionType.QueuedConnection)

    # ---------------------------------------------------------------- 发布

    def publish(self, event: object) -> None:
        """发布一条变更。任意线程可调用；实际分发异步发生在总线线程。"""
        if not isinstance(event, (NodeContentChanged, NodeMetaChanged, NodeStructureChanged)):
            raise TypeError(f"不认识的工作区事件：{type(event).__name__}")
        with self._lock:
            epoch = self._epoch
        self._raised.emit((epoch, event))

    def publish_content(self, node_id: str, generation: int, origin: Origin | None = None) -> None:
        """发布一次内容变更。``generation`` 由 :class:`ContentVersions` 分配。"""
        self.publish(NodeContentChanged(node_id, generation, origin or Origin.USER))

    # ---------------------------------------------------------------- 订阅

    def subscribe(
        self,
        *,
        owner: QObject,
        slot: Callable[[object], None],
        topics: Iterable[Topic],
        node_ids: Iterable[str] | None = None,
        ignore_origins: Iterable[Origin] = (),
        coalesce_ms: int = _DEFAULT_COALESCE_MS,
        max_wait_ms: int = _DEFAULT_MAX_WAIT_MS,
    ) -> SubscriptionHandle:
        """
        订阅工作区变更。

        Args:
            owner: 订阅方对象，必须是 ``QObject``。销毁时自动退订。
            slot: 收到事件时调用的函数，签名 ``slot(event)``。
            topics: 关心哪些主题。
            node_ids: 关心的节点。``None`` 表示全部节点（树这类全局视图）。
            ignore_origins: 命中这些来源时不刷新（订阅方已用别的路径处理过）。
            coalesce_ms: 合并窗口。同一节点在窗口内多次变更只投递最后一次。
            max_wait_ms: 上限。持续高频写入时也保证这么久投递一次，避免刷新被饿死。

        Raises:
            TypeError: ``owner`` 不是 ``QObject``。这从源头杜绝“lambda 捕获 self
                导致退订失效”。
        """
        if not isinstance(owner, QObject):
            raise TypeError("订阅 owner 必须是 QObject，否则无法自动退订")
        if coalesce_ms < 0:
            coalesce_ms = 0
        if max_wait_ms < coalesce_ms:
            max_wait_ms = coalesce_ms

        key = next(self._ids)
        subscription = _Subscription(
            key=key,
            owner=owner,
            topics=frozenset(topics),
            node_ids=None if node_ids is None else frozenset(node_ids),
            ignore_origins=frozenset(ignore_origins),
            coalesce_ms=coalesce_ms,
            max_wait_ms=max_wait_ms,
            slot=slot,
        )
        subscription.timer = self._make_timer(subscription)
        with self._lock:
            self._subs[key] = subscription
        owner.destroyed.connect(lambda _obj=None, k=key: self.unsubscribe(k))
        return SubscriptionHandle(self, key)

    def unsubscribe(self, key: int) -> None:
        """按句柄键退订。重复调用无副作用。"""
        with self._lock:
            subscription = self._subs.pop(key, None)
            if subscription is None:
                return
            subscription.closed = True
            subscription.pending.clear()
            pending_timer = subscription.timer
            subscription.timer = None
        # 计时器是总线的子对象，只停表、不 deleteLater：删除队列和 Python 回收
        # 同时作用在同一个 C++ 对象上会让进程直接 abort。
        _stop_timer(pending_timer)

    def clear(self) -> None:
        """丢掉所有待投递项与已投递代次。切换或关闭工作区时调用。"""
        with self._lock:
            self._epoch += 1
            for subscription in self._subs.values():
                subscription.pending.clear()
                subscription.delivered.clear()
                subscription.first_pending_at = 0.0
                _stop_timer(subscription.timer)

    def close_all(self) -> None:
        """退订全部并停止计时器。窗口关闭时调用。"""
        with self._lock:
            keys = list(self._subs)
        for key in keys:
            self.unsubscribe(key)

    # ---------------------------------------------------------------- 分发

    def _make_timer(self, subscription: _Subscription) -> QTimer:
        timer = QTimer(self)
        timer.setSingleShot(True)
        timer.setInterval(max(0, subscription.coalesce_ms))
        timer.timeout.connect(lambda s=subscription: self._flush(s))
        return timer

    def _on_raised(self, payload: object) -> None:
        """在总线线程接收一次发布，按订阅过滤后进入合并窗口。"""
        if not isinstance(payload, tuple) or len(payload) != 2:
            return
        epoch, event = payload
        now = time.monotonic()
        due: list[_Subscription] = []
        with self._lock:
            if epoch != self._epoch:
                # 这条事件属于已经切换掉的工作区。
                return
            for subscription in list(self._subs.values()):
                if subscription.closed or not self._accept(subscription, event):
                    continue
                if not self._enqueue(subscription, event):
                    continue
                if subscription.timer is None:
                    continue
                if subscription.first_pending_at and (now - subscription.first_pending_at) * 1000 >= subscription.max_wait_ms:
                    due.append(subscription)
                elif not subscription.timer.isActive():
                    subscription.first_pending_at = now
                    subscription.timer.start()
        for subscription in due:
            self._flush(subscription)

    def _accept(self, subscription: _Subscription, event: object) -> bool:
        """主题与节点是否匹配。内容事件额外做代次与来源判定。"""
        if isinstance(event, NodeContentChanged):
            if not subscription.wants(Topic.CONTENT, event.node_id):
                return False
            if event.origin in subscription.ignore_origins:
                # 订阅方已用别的路径处理过这次变更，记为已投递，之后不补投。
                previous = subscription.delivered.get(event.node_id, 0)
                if event.generation > previous:
                    subscription.delivered[event.node_id] = event.generation
                return False
            return event.generation > subscription.delivered.get(event.node_id, 0)
        if isinstance(event, NodeMetaChanged):
            return subscription.wants(Topic.META, event.node_id)
        if isinstance(event, NodeStructureChanged):
            return Topic.STRUCTURE in subscription.topics
        return False

    def _enqueue(self, subscription: _Subscription, event: object) -> bool:
        """把事件放进待投递表。内容事件只保留最新代次。"""
        if isinstance(event, NodeContentChanged):
            key = f"content:{event.node_id}"
            existing = subscription.pending.get(key)
            if isinstance(existing, NodeContentChanged) and existing.generation >= event.generation:
                return False
            subscription.pending[key] = event
            return True
        if isinstance(event, NodeMetaChanged):
            key = f"meta:{event.node_id}"
            existing = subscription.pending.get(key)
            if isinstance(existing, NodeMetaChanged):
                subscription.pending[key] = NodeMetaChanged(
                    event.node_id,
                    existing.keys | event.keys,
                    event.origin,
                )
            else:
                subscription.pending[key] = event
            return True
        if isinstance(event, NodeStructureChanged):
            key = f"structure:{event.kind}"
            existing = subscription.pending.get(key)
            if isinstance(existing, NodeStructureChanged):
                subscription.pending[key] = NodeStructureChanged(
                    existing.parent_ids | event.parent_ids,
                    existing.node_ids | event.node_ids,
                    event.kind,
                    event.origin,
                )
            else:
                subscription.pending[key] = event
            return True
        return False

    def _flush(self, subscription: _Subscription) -> None:
        """把待投递项按稳定顺序逐个交给订阅方。串行调用，槽内再发布进入下一轮。"""
        with self._lock:
            if subscription.closed:
                return
            items = sorted(subscription.pending.items())
            subscription.pending.clear()
            subscription.first_pending_at = 0.0
            _stop_timer(subscription.timer)
            for _key, event in items:
                if isinstance(event, NodeContentChanged):
                    previous = subscription.delivered.get(event.node_id, 0)
                    if event.generation > previous:
                        subscription.delivered[event.node_id] = event.generation

        for _key, event in items:
            if isinstance(event, NodeContentChanged) and self._node_exists is not None:
                if not self._node_exists(event.node_id):
                    continue
            try:
                subscription.slot(event)
            except Exception:  # noqa: BLE001
                logger.exception(
                    "工作区事件订阅方抛错: owner={} topic={}",
                    type(subscription.owner).__name__,
                    getattr(event, "topic", "?"),
                )
