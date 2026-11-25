"""设置动作与工具栏筛选框：宿主契约齐全，且不再依赖主窗口即可验证。"""

from __future__ import annotations

from typing import Any

import pytest
from PySide6.QtWidgets import QApplication

from fx.ui.main_window import MainWindow
from fx.ui.settings_actions import SettingsActionHost, SettingsActions
from fx.ui.workspace_filter_box import WorkspaceFilterBox, WorkspaceFilterHost


def test_main_window_implements_every_settings_action_host_member() -> None:
    missing = sorted(n for n in SettingsActionHost.__protocol_attrs__ if not hasattr(MainWindow, n))
    assert missing == []


def test_main_window_implements_every_workspace_filter_host_member() -> None:
    missing = sorted(n for n in WorkspaceFilterHost.__protocol_attrs__ if not hasattr(MainWindow, n))
    assert missing == []


class _FakeStatusBar:
    def __init__(self) -> None:
        self.messages: list[str] = []

    def show_info(self, msg: str, timeout: int = 5000) -> None:
        del timeout
        self.messages.append(msg)


class _FakeHost:
    def __init__(self) -> None:
        self.status_bar = _FakeStatusBar()
        self.calls: list[str] = []

    def widget(self) -> Any:
        return None

    def apply_main_window_title(self) -> None:
        self.calls.append("title")

    def refresh_navigation_panel_actions(self) -> None:
        self.calls.append("navigation")

    def refresh_all_spreadsheet_validity_highlights(self) -> None:
        self.calls.append("validity")

    def refresh_all_spreadsheet_goal_seek_ui(self) -> None:
        self.calls.append("goal_seek")

    def refresh_all_spreadsheet_generation_ui(self) -> None:
        self.calls.append("generation")


class _FakeDialog:
    """替换真实对话框：``exec`` 返回预设结果并记录是否被打开。"""

    accepted = True
    opened = 0

    def __init__(self, parent: Any = None) -> None:
        type(self).opened += 1

    def exec(self) -> bool:
        return type(self).accepted


def _dialog_stub(monkeypatch: pytest.MonkeyPatch, name: str, *, accepted: bool) -> type[_FakeDialog]:
    class _Stub(_FakeDialog):
        pass

    _Stub.accepted = accepted
    monkeypatch.setattr(f"fx.ui.settings_actions.{name}", _Stub)
    return _Stub


def test_open_system_name_settings_refreshes_title_when_accepted(monkeypatch: pytest.MonkeyPatch) -> None:
    _dialog_stub(monkeypatch, "SystemNameSettingsDialog", accepted=True)
    host = _FakeHost()
    SettingsActions(host).open_system_name_settings()
    assert host.calls == ["title"]
    assert host.status_bar.messages == ["已保存系统名称"]


def test_open_validity_period_settings_skips_refresh_when_rejected(monkeypatch: pytest.MonkeyPatch) -> None:
    _dialog_stub(monkeypatch, "ValidityPeriodSettingsDialog", accepted=False)
    host = _FakeHost()
    SettingsActions(host).open_validity_period_settings()
    assert host.calls == []
    assert host.status_bar.messages == []


def test_open_excel_goal_seek_settings_refreshes_tables(monkeypatch: pytest.MonkeyPatch) -> None:
    _dialog_stub(monkeypatch, "ExcelGoalSeekSettingsDialog", accepted=True)
    host = _FakeHost()
    SettingsActions(host).open_excel_goal_seek_settings()
    assert host.calls == ["goal_seek"]


def test_open_document_generation_settings_refreshes_tables(monkeypatch: pytest.MonkeyPatch) -> None:
    _dialog_stub(monkeypatch, "DocumentGenerationSettingsDialog", accepted=True)
    host = _FakeHost()
    SettingsActions(host).open_document_generation_settings()
    assert host.calls == ["generation"]
    assert host.status_bar.messages == ["已保存生成文档规则"]


def test_open_template_library_never_shows_saved_hint(monkeypatch: pytest.MonkeyPatch) -> None:
    stub = _dialog_stub(monkeypatch, "TemplateLibraryDialog", accepted=True)
    host = _FakeHost()
    SettingsActions(host).open_template_library()
    assert stub.opened == 1
    assert host.status_bar.messages == []


def test_open_ocr_settings_shows_saved_hint(monkeypatch: pytest.MonkeyPatch) -> None:
    _dialog_stub(monkeypatch, "OcrSettingsDialog", accepted=True)
    host = _FakeHost()
    SettingsActions(host).open_ocr_settings()
    assert host.status_bar.messages == ["已保存 OCR 模型设置"]


def test_workspace_filter_box_opens_tab_after_debounce(qtbot) -> None:
    class _Host:
        status_bar = _FakeStatusBar()

        def __init__(self) -> None:
            self.queries: list[str] = []

        def open_workspace_filter_tab(self, query: str) -> None:
            self.queries.append(query)

    host = _Host()
    box = WorkspaceFilterBox(host)
    qtbot.addWidget(box)
    box.setText("报告")
    assert host.queries == []
    qtbot.waitUntil(lambda: host.queries == ["报告"], timeout=2000)


def test_workspace_filter_box_submit_is_immediate(qtbot) -> None:
    class _Host:
        status_bar = _FakeStatusBar()

        def __init__(self) -> None:
            self.queries: list[str] = []

        def open_workspace_filter_tab(self, query: str) -> None:
            self.queries.append(query)

    host = _Host()
    box = WorkspaceFilterBox(host)
    qtbot.addWidget(box)
    box.setText("合同")
    box.returnPressed.emit()
    assert host.queries == ["合同"]

    host.queries.clear()
    box.setText("   ")
    box.returnPressed.emit()
    assert host.queries == []
    assert host.status_bar.messages == ["请输入筛选关键字"]


def test_main_window_toolbar_hosts_the_filter_box(tmp_path, qapp) -> None:  # noqa: ARG001
    from fx.services.workspace_registry import AppPaths, WorkspaceRegistryService
    from fx.ui.document_area_keys import TAB_KEY_PROPERTY, TAB_KEY_WORKSPACE_FILTER

    app_paths = AppPaths(tmp_path / "appdata")
    registry = WorkspaceRegistryService(app_paths)
    window = MainWindow(app_paths, registry.ensure_active_workspace("筛选空间"))
    try:
        box = window.findChild(WorkspaceFilterBox)
        assert isinstance(box, WorkspaceFilterBox)
        box.setText("台账")
        box.returnPressed.emit()
        tabs = window.document_area.tabs
        keys = [tabs.widget(i).property(TAB_KEY_PROPERTY) for i in range(tabs.count())]
        assert TAB_KEY_WORKSPACE_FILTER in keys
        box.clear()
    finally:
        window.workspace.close()
        window.deleteLater()
        QApplication.processEvents()
