"""工作区变更总线的业务联动：VFS 写入 → 订阅方刷新，以及去重与自忽略。

机制本身在 ``tests/test_workspace_events.py``；这里验证真实接线：
``VirtualFsService`` 写字节会发布内容事件，CAD 面板订阅后能收到外部保存，
而 CAD 自己写点不会让表格整本重读。
"""

from __future__ import annotations

import time
from io import BytesIO

import pytest
from openpyxl import Workbook

from fx.features.crossing_net.domain.crossing_net import CrossingNetPrefs
from fx.core.vfs.service import ROOT_NODE_ID, VirtualFsService
from fx.core.workspace.catalog import WorkspaceCatalog
from fx.core.workspace.versions import ContentVersions
from fx.core.events.workspace_types import (
    NodeContentChanged,
    Origin,
    Topic,
    origin,
)
from fx.presentation.adapters.qt_workspace_events import QtWorkspaceEventAdapter


def _workbook_bytes(*, left_x: float | None = 855.786) -> bytes:
    """点位表：N159-N160 行，左塔挂点可留空模拟用户删除。"""
    wb = Workbook()
    ws = wb.active
    ws.title = "跨越封网"
    ws["A1"] = "档号"
    ws["B1"] = "左塔挂点X坐标"
    ws["C1"] = "左塔挂点Y坐标"
    ws["A2"] = "N159-N160"
    if left_x is not None:
        ws["B2"] = left_x
        ws["C2"] = 256.349
    out = BytesIO()
    wb.save(out)
    return out.getvalue()


def _pump(qapp, ms: int = 500) -> None:
    deadline = time.monotonic() + ms / 1000.0
    while time.monotonic() < deadline:
        qapp.processEvents()
        time.sleep(0.01)


class _Collector:
    """把收到的事件存起来，断言次数与代次。"""

    def __init__(self) -> None:
        self.events: list[NodeContentChanged] = []

    def take(self, event: object) -> None:
        if isinstance(event, NodeContentChanged):
            self.events.append(event)


@pytest.fixture
def bus(qapp):  # noqa: ARG001
    events = QtWorkspaceEventAdapter()
    yield events
    events.close_all()


def test_vfs_write_publishes_content_event(vfs: VirtualFsService, bus: QtWorkspaceEventAdapter, qapp) -> None:
    """写字节成功后发布一次内容事件，代次从 1 开始。"""
    from PySide6.QtCore import QObject

    versions = ContentVersions()
    # 用带总线的 VFS 替换测试夹具里的实例，模拟主窗口的接线。
    bound = VirtualFsService(vfs._session, vfs._storage, versions=versions, events=bus)  # noqa: SLF001
    folder = bound.create_folder(ROOT_NODE_ID, "数据文件")
    node = bound.create_file(folder.id, "date.xlsx", _workbook_bytes())

    owner = QObject()
    collector = _Collector()
    bus.subscribe(owner=owner, slot=collector.take, topics={Topic.CONTENT}, node_ids={node.id})
    # 清掉建文件时那一次。
    _pump(qapp)
    collector.events.clear()

    bound.write_file_bytes(node.id, _workbook_bytes(left_x=900.0))
    _pump(qapp)

    assert len(collector.events) == 1
    assert collector.events[0].node_id == node.id
    assert collector.events[0].generation == versions.current(node.id)


def test_catalog_vfs_instances_share_versions_and_events(tmp_path, qapp) -> None:  # noqa: ARG001
    """``catalog.vfs()`` 每次新建实例，但代次和总线是同一个。"""
    from fx.core.vfs.service import ROOT_NODE_ID as ROOT

    root = tmp_path / "workspace"
    root.mkdir()
    (root / "data").mkdir(parents=True)
    from fx.persistence.session import init_catalog_db

    init_catalog_db(root)
    events = QtWorkspaceEventAdapter()
    try:
        catalog = WorkspaceCatalog(root, events=events)
        try:
            first = catalog.vfs()
            folder = first.create_folder(ROOT, "数据文件")
            node = first.create_file(folder.id, "date.xlsx", b"v1")

            second = catalog.vfs()
            second.write_file_bytes(node.id, b"v2")
            _pump(qapp)

            assert catalog.versions.current(node.id) == 2
        finally:
            catalog.close()
    finally:
        events.close_all()


def test_cad_pick_origin_is_ignored_by_spreadsheet_subscription(bus: QtWorkspaceEventAdapter, qapp) -> None:  # noqa: ARG001
    """CAD 写点带 ``cad_pick`` 来源：表格订阅忽略它，不触发整表重读。"""
    from PySide6.QtCore import QObject

    versions = ContentVersions()
    sheet_owner = QObject()
    cad_owner = QObject()
    sheet_seen = _Collector()
    cad_seen = _Collector()

    bus.subscribe(
        owner=sheet_owner,
        slot=sheet_seen.take,
        topics={Topic.CONTENT},
        node_ids={"book"},
        ignore_origins={Origin.CAD_PICK},
    )
    bus.subscribe(
        owner=cad_owner,
        slot=cad_seen.take,
        topics={Topic.CONTENT},
        node_ids={"book"},
        ignore_origins={Origin.CAD_PICK},
    )
    generation = versions.bump("book")
    bus.publish(NodeContentChanged("book", generation, Origin.CAD_PICK))
    _pump(qapp)

    assert sheet_seen.events == []
    assert cad_seen.events == []

    # 外部 Excel 保存同一节点：两边都应收到。
    generation = versions.bump("book")
    bus.publish(NodeContentChanged("book", generation, Origin.EXTERNAL_EXCEL))
    _pump(qapp)

    assert len(sheet_seen.events) == 1
    assert len(cad_seen.events) == 1


def test_origin_context_marks_write_source(bus: QtWorkspaceEventAdapter) -> None:
    """``origin()`` 上下文让写入方声明来源，不必穿透函数签名。"""
    from fx.core.events.workspace_types import current_origin

    assert current_origin() is Origin.USER
    with origin(Origin.GOAL_SEEK):
        assert current_origin() is Origin.GOAL_SEEK
    assert current_origin() is Origin.USER


def test_panel_reload_skips_stale_generation() -> None:
    """后台重读结果比已应用的旧时被丢弃，不覆盖更新的数据。"""
    from types import SimpleNamespace

    from fx.features.crossing_net.infrastructure.points_store import CrossingPointsTable
    from fx.features.crossing_net.presentation.panel import CrossingNetPanel

    panel = CrossingNetPanel.__new__(CrossingNetPanel)
    panel._applied_generation = 5
    applied: list[object] = []
    panel._apply_table = lambda table: applied.append(table)  # type: ignore[method-assign]
    stale = CrossingPointsTable(span_name="N159-N160")
    fresh = CrossingPointsTable(span_name="N159-N160")

    panel._on_reload_finished(stale, 3)
    assert applied == []
    panel._on_reload_finished(fresh, 6)
    assert applied == [fresh]
    assert panel._applied_generation == 6
