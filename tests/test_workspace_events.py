"""工作区变更总线：去重、代次、来源忽略、退订、跨线程与串行投递。"""

from __future__ import annotations

import threading
import time

import pytest
from PySide6.QtCore import QObject

from fx.core.workspace.versions import ContentVersions
from fx.core.events.workspace_types import (
    NodeContentChanged,
    NodeMetaChanged,
    NodeStructureChanged,
    Origin,
    Topic,
)
from fx.presentation.adapters.qt_workspace_events import QtWorkspaceEventAdapter


class _Recorder(QObject):
    """记录收到的事件，便于断言次数与顺序。"""

    def __init__(self) -> None:
        super().__init__()
        self.events: list[object] = []

    def take(self, event: object) -> None:
        self.events.append(event)

    @property
    def contents(self) -> list[NodeContentChanged]:
        return [e for e in self.events if isinstance(e, NodeContentChanged)]


def _pump(qapp, ms: int = 400) -> None:
    """跑事件循环，让合并计时器到期。"""
    deadline = time.monotonic() + ms / 1000.0
    while time.monotonic() < deadline:
        qapp.processEvents()
        time.sleep(0.01)


@pytest.fixture
def bus(qapp):  # noqa: ARG001
    events = QtWorkspaceEventAdapter()
    yield events
    events.close_all()


def test_one_write_delivers_once(bus: QtWorkspaceEventAdapter, qapp) -> None:  # noqa: ARG001
    """一次内容变更只投递一次。"""
    versions = ContentVersions()
    owner = _Recorder()
    bus.subscribe(owner=owner, slot=owner.take, topics={Topic.CONTENT}, node_ids={"n1"})
    bus.publish_content("n1", versions.bump("n1"))
    _pump(qapp)
    assert len(owner.contents) == 1
    assert owner.contents[0].node_id == "n1"


def test_five_writes_coalesce_to_latest_generation(bus: QtWorkspaceEventAdapter, qapp) -> None:  # noqa: ARG001
    """同一节点连续写入只投递一次，代次是最后一次。"""
    versions = ContentVersions()
    owner = _Recorder()
    bus.subscribe(owner=owner, slot=owner.take, topics={Topic.CONTENT}, node_ids={"n1"})
    for _ in range(5):
        bus.publish_content("n1", versions.bump("n1"))
    _pump(qapp)
    assert len(owner.contents) == 1
    assert owner.contents[0].generation == 5


def test_other_node_is_not_delivered(bus: QtWorkspaceEventAdapter, qapp) -> None:  # noqa: ARG001
    """订阅只覆盖自己声明的节点。"""
    versions = ContentVersions()
    owner = _Recorder()
    bus.subscribe(owner=owner, slot=owner.take, topics={Topic.CONTENT}, node_ids={"n1"})
    bus.publish_content("n2", versions.bump("n2"))
    _pump(qapp)
    assert owner.contents == []


def test_ignored_origin_marks_generation_as_delivered(bus: QtWorkspaceEventAdapter, qapp) -> None:  # noqa: ARG001
    """忽略的来源不调槽，但同一代次之后也不会补投。"""
    versions = ContentVersions()
    owner = _Recorder()
    bus.subscribe(
        owner=owner,
        slot=owner.take,
        topics={Topic.CONTENT},
        node_ids={"n1"},
        ignore_origins={Origin.CAD_PICK},
    )
    generation = versions.bump("n1")
    bus.publish(NodeContentChanged("n1", generation, Origin.CAD_PICK))
    _pump(qapp)
    assert owner.contents == []
    # 同一代次用别的来源再发一次，也不应补投。
    bus.publish(NodeContentChanged("n1", generation, Origin.USER))
    _pump(qapp)
    assert owner.contents == []


def test_new_generation_after_ignored_one_is_delivered(bus: QtWorkspaceEventAdapter, qapp) -> None:  # noqa: ARG001
    """忽略一次之后，更新的代次仍要投递。"""
    versions = ContentVersions()
    owner = _Recorder()
    bus.subscribe(
        owner=owner,
        slot=owner.take,
        topics={Topic.CONTENT},
        node_ids={"n1"},
        ignore_origins={Origin.CAD_PICK},
    )
    bus.publish(NodeContentChanged("n1", versions.bump("n1"), Origin.CAD_PICK))
    bus.publish(NodeContentChanged("n1", versions.bump("n1"), Origin.EXTERNAL_EXCEL))
    _pump(qapp)
    assert len(owner.contents) == 1
    assert owner.contents[0].generation == 2


def test_destroyed_owner_is_unsubscribed(bus: QtWorkspaceEventAdapter, qapp) -> None:  # noqa: ARG001
    """订阅方销毁后再发布不回调、不报错。"""
    from PySide6.QtCore import QCoreApplication, QEvent

    versions = ContentVersions()
    owner = _Recorder()
    bus.subscribe(owner=owner, slot=owner.take, topics={Topic.CONTENT}, node_ids={"n1"})
    owner.deleteLater()
    QCoreApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete.value)
    qapp.processEvents()
    bus.publish_content("n1", versions.bump("n1"))
    _pump(qapp)
    assert owner.contents == []


def test_non_qobject_owner_is_rejected(bus: QtWorkspaceEventAdapter) -> None:
    """非 QObject 订阅方直接拒绝，避免 lambda 捕获 self 导致退订失效。"""

    class _Plain:
        def take(self, _event: object) -> None:
            pass

    plain = _Plain()
    with pytest.raises(TypeError):
        bus.subscribe(owner=plain, slot=plain.take, topics={Topic.CONTENT})  # type: ignore[arg-type]


def test_publish_inside_slot_does_not_recurse(bus: QtWorkspaceEventAdapter, qapp) -> None:  # noqa: ARG001
    """槽内再发布时进入下一轮，不在同一次投递里递归。"""
    versions = ContentVersions()
    seen: list[int] = []
    owner = QObject()

    def slot(event: object) -> None:
        if not isinstance(event, NodeContentChanged):
            return
        seen.append(event.generation)
        if event.generation == 1:
            bus.publish_content("n1", versions.bump("n1"))

    bus.subscribe(owner=owner, slot=slot, topics={Topic.CONTENT}, node_ids={"n1"})
    bus.publish_content("n1", versions.bump("n1"))
    _pump(qapp, 600)
    assert seen == [1, 2]


def test_publish_from_worker_thread_reaches_bus_thread(bus: QtWorkspaceEventAdapter, qapp) -> None:  # noqa: ARG001
    """工作线程发布不崩，主线程收到。"""
    versions = ContentVersions()
    owner = _Recorder()
    bus.subscribe(owner=owner, slot=owner.take, topics={Topic.CONTENT}, node_ids={"n1"})

    def worker() -> None:
        bus.publish_content("n1", versions.bump("n1"))

    thread = threading.Thread(target=worker)
    thread.start()
    thread.join()
    _pump(qapp)
    assert len(owner.contents) == 1


def test_slot_exception_does_not_block_other_subscribers(bus: QtWorkspaceEventAdapter, qapp) -> None:  # noqa: ARG001
    """一个订阅方抛错，另一个仍能收到。"""
    versions = ContentVersions()
    bad_owner = QObject()
    good = _Recorder()

    def boom(_event: object) -> None:
        raise RuntimeError("订阅方自己坏了")

    bus.subscribe(owner=bad_owner, slot=boom, topics={Topic.CONTENT}, node_ids={"n1"})
    bus.subscribe(owner=good, slot=good.take, topics={Topic.CONTENT}, node_ids={"n1"})
    bus.publish_content("n1", versions.bump("n1"))
    _pump(qapp)
    assert len(good.contents) == 1


def test_meta_events_merge_keys(bus: QtWorkspaceEventAdapter, qapp) -> None:  # noqa: ARG001
    """同一节点连续两次元数据变更合并成一条，键取并集。"""
    owner = _Recorder()
    bus.subscribe(owner=owner, slot=owner.take, topics={Topic.META}, node_ids={"n1"})
    bus.publish(NodeMetaChanged("n1", frozenset({"a"}), Origin.USER))
    bus.publish(NodeMetaChanged("n1", frozenset({"b"}), Origin.USER))
    _pump(qapp)
    assert len(owner.events) == 1
    event = owner.events[0]
    assert isinstance(event, NodeMetaChanged)
    assert event.keys == frozenset({"a", "b"})


def test_structure_events_merge_parents(bus: QtWorkspaceEventAdapter, qapp) -> None:  # noqa: ARG001
    """批量新建合并成一次结构事件，父节点取并集。"""
    owner = _Recorder()
    bus.subscribe(owner=owner, slot=owner.take, topics={Topic.STRUCTURE})
    bus.publish(NodeStructureChanged(frozenset({"p1"}), frozenset({"c1"}), "created", Origin.USER))
    bus.publish(NodeStructureChanged(frozenset({"p2"}), frozenset({"c2"}), "created", Origin.USER))
    _pump(qapp)
    assert len(owner.events) == 1
    event = owner.events[0]
    assert isinstance(event, NodeStructureChanged)
    assert event.parent_ids == frozenset({"p1", "p2"})
    assert event.node_ids == frozenset({"c1", "c2"})


def test_max_wait_forces_periodic_delivery(bus: QtWorkspaceEventAdapter, qapp) -> None:  # noqa: ARG001
    """持续高频写入时，最长 max_wait_ms 也要投递一次，避免刷新被饿死。"""
    versions = ContentVersions()
    owner = _Recorder()
    bus.subscribe(
        owner=owner,
        slot=owner.take,
        topics={Topic.CONTENT},
        node_ids={"n1"},
        coalesce_ms=50,
        max_wait_ms=100,
    )
    for _ in range(30):
        bus.publish_content("n1", versions.bump("n1"))
        qapp.processEvents()
        time.sleep(0.01)
    _pump(qapp, 300)
    assert len(owner.contents) >= 2


def test_clear_drops_pending(bus: QtWorkspaceEventAdapter, qapp) -> None:  # noqa: ARG001
    """切换工作区时清空待投递项，旧事件不再刷到新界面。"""
    versions = ContentVersions()
    owner = _Recorder()
    bus.subscribe(owner=owner, slot=owner.take, topics={Topic.CONTENT}, node_ids={"n1"})
    bus.publish_content("n1", versions.bump("n1"))
    bus.clear()
    _pump(qapp)
    assert owner.contents == []


def test_unknown_node_is_skipped_when_guard_provided(qapp) -> None:  # noqa: ARG001
    """节点已删除时不再投递，避免订阅方去读不存在的节点。"""
    events = QtWorkspaceEventAdapter(node_exists=lambda node_id: node_id != "gone")
    owner = _Recorder()
    events.subscribe(owner=owner, slot=owner.take, topics={Topic.CONTENT}, node_ids={"gone"})
    events.publish_content("gone", 1)
    _pump(qapp)
    assert owner.contents == []
    events.close_all()


def test_versions_bump_is_monotonic_and_thread_safe() -> None:
    """代次只增不减，多线程 bump 不重号。"""
    versions = ContentVersions()
    seen: list[int] = []
    lock = threading.Lock()

    def bump_many() -> None:
        for _ in range(100):
            value = versions.bump("n1")
            with lock:
                seen.append(value)

    threads = [threading.Thread(target=bump_many) for _ in range(4)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()
    assert len(set(seen)) == 400
    assert versions.current("n1") == 400


def test_versions_forget_and_reset() -> None:
    """删除节点或切换工作区后代次归零。"""
    versions = ContentVersions()
    versions.bump("n1")
    versions.forget("n1")
    assert versions.current("n1") == 0
    versions.bump("n2")
    versions.reset()
    assert versions.current("n2") == 0
