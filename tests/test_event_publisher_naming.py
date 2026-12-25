"""事件发布命名与旧入口清理。

Core 只依赖 ``EventPublisherPort``；进程内同步实现是 ``InProcessEventBus``；
界面投递由 ``QtWorkspaceEventAdapter`` 承担。旧 ``fx.services.workspace_events``
入口不得再存在。
"""

from __future__ import annotations

from pathlib import Path

from fx.core.events import EventPublisherPort, InProcessEventBus
from fx.core.events.contracts import NodeContentChangedEvent
from fx.presentation.adapters.qt_workspace_events import QtWorkspaceEventAdapter

SRC = Path(__file__).resolve().parents[1] / "src" / "fx"


def test_in_process_bus_notifies_subscribers() -> None:
    """进程内总线按订阅顺序把已提交事实交给处理函数。"""
    bus = InProcessEventBus()
    received: list[object] = []
    bus.subscribe(received.append)
    event = NodeContentChangedEvent("node-1", 1, "user")
    bus.publish(event)
    assert received == [event]


def test_in_process_bus_and_qt_adapter_satisfy_port() -> None:
    """Bus 与 Qt Adapter 都提供 Port 要求的 ``publish``。"""
    assert callable(InProcessEventBus().publish)
    assert hasattr(EventPublisherPort, "publish")
    assert callable(QtWorkspaceEventAdapter.publish)


def test_legacy_workspace_events_entry_is_gone() -> None:
    """旧 services 工作区事件入口已经删除。"""
    assert not (SRC / "services").exists()
    assert not (SRC / "services" / "workspace_events").exists()


def test_core_event_modules_export_new_names_only() -> None:
    """Core 事件包只导出新名字，不再暴露旧 ``EventPublisher``。"""
    import fx.core.events as events
    import fx.core.events.contracts as contracts
    import fx.core.events.publisher as publisher

    assert "EventPublisherPort" in events.__all__
    assert "InProcessEventBus" in events.__all__
    assert "EventPublisher" not in events.__all__
    assert not hasattr(publisher, "EventPublisher")
    assert not hasattr(contracts, "EventPublisher")
    assert publisher.EventPublisherPort is EventPublisherPort
    assert contracts.InProcessEventBus is InProcessEventBus


def test_ui_uses_core_excel_sheet_listing() -> None:
    """导入对话框列出工作表时走 Core Excel 引擎，不直接打开 openpyxl。"""
    text = (SRC / "ui" / "dialogs" / "data_import_dialog.py").read_text(encoding="utf-8")
    assert "list_sheet_names_from_path" in text
    assert "openpyxl" not in text
