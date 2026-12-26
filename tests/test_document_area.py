"""内容区 Tab 生命周期：单例复用、删除联动关闭、重命名刷新标题。

这些行为原先写在 ``MainWindow`` 内部，只能靠手点验证；抽到
:class:`~fx.ui.document_area.DocumentAreaController` 后即可直接驱动。
"""

from __future__ import annotations

import time
from collections.abc import Iterator
from io import BytesIO
from pathlib import Path

import pytest
from openpyxl import Workbook

from fx.core.vfs.service import ROOT_NODE_ID
from fx.core.workspace.registry import AppPaths, WorkspaceRegistryService
from fx.ui.document_area import DocumentAreaController
from fx.ui.document_area_keys import (
    TAB_KEY_NAVIGATION,
    TAB_KEY_PROPERTY,
    TAB_KEY_TASK_CENTER,
    TAB_KEY_WORKSPACE_FILTER,
    export_tab_key,
    folder_tab_key,
    preview_tab_key,
)
from fx.features.map.presentation.sheet_session import session_for
from fx.features.map.presentation.export_tab import OvitalMapExportTab
from fx.features.map.presentation.preview_tab import OvitalMapPreviewTab
from fx.ui.main_window import MainWindow
from fx.ui.tabs import FolderBrowseTab, SpreadsheetTab, WorkspaceFilterTab
from fx.ui.welcome_tab import NavigationPanelTab


@pytest.fixture
def window(tmp_path: Path, qapp) -> Iterator[MainWindow]:  # noqa: ARG001
    app_paths = AppPaths(tmp_path / "appdata")
    registry = WorkspaceRegistryService(app_paths)
    main = MainWindow(app_paths, registry.ensure_active_workspace("内容区"))
    try:
        yield main
    finally:
        main.document_area.close_all_tabs()
        deadline = time.monotonic() + 5
        while main.workspace.active_task_leases() and time.monotonic() < deadline:
            qapp.processEvents()
            time.sleep(0.01)
        main.workspace.close()
        main.deleteLater()


def _keys(docs: DocumentAreaController) -> list[object]:
    return [docs.tabs.widget(i).property(TAB_KEY_PROPERTY) for i in range(docs.tabs.count())]


def _two_sheet_workbook() -> bytes:
    wb = Workbook()
    wb.active.title = "甲表"
    wb.create_sheet("乙表")
    buf = BytesIO()
    wb.save(buf)
    return buf.getvalue()


def test_open_folder_tab_is_reused_and_keeps_single_instance(window: MainWindow) -> None:
    docs = window.document_area
    vfs = window.workspace.require_vfs()
    folder = vfs.create_folder(ROOT_NODE_ID, "方案")

    docs.open_folder_tab(folder.id)
    docs.open_folder_tab(folder.id)

    assert docs.tabs.count() == 2
    assert docs.current_tab() is docs.tabs.widget(1)
    assert _keys(docs)[1] == folder_tab_key(folder.id)
    assert isinstance(docs.tabs.widget(1), FolderBrowseTab)


def test_open_node_routes_folder_and_unpreviewable_file(
    window: MainWindow, monkeypatch: pytest.MonkeyPatch
) -> None:
    """文件夹建浏览 Tab；没有预览注册的文件交系统默认程序。"""
    docs = window.document_area
    vfs = window.workspace.require_vfs()
    folder = vfs.create_folder(ROOT_NODE_ID, "附件")
    doc = vfs.create_file(folder.id, "说明.txt", b"hello")

    docs.open_node(folder.id)
    assert isinstance(docs.tabs.widget(1), FolderBrowseTab)

    opened: list[str] = []
    monkeypatch.setattr(
        window,
        "open_node_with_system_default",
        lambda node_id, **_kw: opened.append(node_id),
    )
    docs.open_node(doc.id)

    assert opened == [doc.id]
    assert docs.tabs.count() == 2


def test_workspace_filter_and_task_center_tabs_are_singletons(window: MainWindow) -> None:
    docs = window.document_area

    docs.open_workspace_filter_tab("方案")
    docs.open_workspace_filter_tab("合同")
    docs.open_task_center_tab()
    docs.open_task_center_tab()

    keys = _keys(docs)
    assert docs.tabs.count() == 3
    assert keys.count(TAB_KEY_WORKSPACE_FILTER) == 1
    assert keys.count(TAB_KEY_TASK_CENTER) == 1
    assert isinstance(docs.tabs.widget(keys.index(TAB_KEY_WORKSPACE_FILTER)), WorkspaceFilterTab)


def test_navigation_tab_cannot_be_closed_by_user(window: MainWindow) -> None:
    docs = window.document_area
    assert isinstance(docs.tabs.widget(0), NavigationPanelTab)

    docs.close_tab_at(0)

    assert docs.tabs.count() == 1
    assert _keys(docs)[0] == TAB_KEY_NAVIGATION


def test_deleted_nodes_close_only_their_own_tabs(window: MainWindow) -> None:
    docs = window.document_area
    vfs = window.workspace.require_vfs()
    dead_folder = vfs.create_folder(ROOT_NODE_ID, "作废")
    dead_child = vfs.create_folder(dead_folder.id, "子目录")
    alive_folder = vfs.create_folder(ROOT_NODE_ID, "在用")

    docs.open_folder_tab(dead_folder.id)
    docs.open_folder_tab(dead_child.id)
    docs.open_folder_tab(alive_folder.id)
    assert docs.tabs.count() == 4

    docs.close_tabs_for_deleted_nodes(frozenset(vfs.subtree_node_ids(dead_folder.id)))

    assert docs.tabs.count() == 2
    assert _keys(docs)[1] == folder_tab_key(alive_folder.id)


def test_reset_drops_previous_workspace_tabs(window: MainWindow) -> None:
    docs = window.document_area
    folder = window.workspace.require_vfs().create_folder(ROOT_NODE_ID, "临时")
    docs.open_folder_tab(folder.id)
    assert docs.tabs.count() == 2

    docs.reset()

    assert docs.tabs.count() == 1
    assert _keys(docs) == [TAB_KEY_NAVIGATION]


def test_rename_updates_folder_tab_title(window: MainWindow) -> None:
    docs = window.document_area
    vfs = window.workspace.require_vfs()
    folder = vfs.create_folder(ROOT_NODE_ID, "旧名称")
    doc = vfs.create_file(folder.id, "记录.txt", b"hello")

    docs.open_folder_tab(folder.id)
    docs.open_node(doc.id)

    vfs.rename(folder.id, "新名称")
    docs.refresh_tab_titles(folder.id)

    idx = _keys(docs).index(folder_tab_key(folder.id))
    assert docs.tabs.tabText(idx) == "新名称"


def test_excel_sheet_tab_switch_replaces_tab_in_place(window: MainWindow) -> None:
    docs = window.document_area
    vfs = window.workspace.require_vfs()
    wb = vfs.create_file(ROOT_NODE_ID, "台账.xlsx", _two_sheet_workbook())

    docs.open_excel_sheet_tab(wb.id, "甲表")
    first = docs.tabs.widget(1)
    assert isinstance(first, SpreadsheetTab)
    key = first.property(TAB_KEY_PROPERTY)
    assert key == preview_tab_key(wb.id)

    docs.replace_spreadsheet_preview_sheet(first, "乙表")

    assert docs.tabs.count() == 2
    replaced = docs.tabs.widget(1)
    assert replaced is not first
    assert replaced.property(TAB_KEY_PROPERTY) == key


_KML = """<?xml version="1.0" encoding="UTF-8"?>
<kml xmlns="http://www.opengis.net/kml/2.2"><Document>
<Placemark><name>线</name><LineString><coordinates>
105.8420,32.4350,0 105.8620,32.4370,0
</coordinates></LineString></Placemark>
</Document></kml>
""".encode()


def test_open_map_export_tab_reuses_one_sheet_and_closes_with_map(
    window: MainWindow, monkeypatch: pytest.MonkeyPatch
) -> None:
    """右键或框选都打开同一页出图。关掉地图页时出图页和会话一起走。"""
    monkeypatch.setattr(OvitalMapExportTab, "_start_preview", lambda self, _settings: None)
    monkeypatch.setattr(OvitalMapExportTab, "_bind_map_tab", lambda self: None)
    docs = window.document_area
    vfs = window.workspace.require_vfs()
    folder = vfs.create_folder(ROOT_NODE_ID, "总平面图")
    node = vfs.create_file(folder.id, "现场.ovkml", _KML)

    first = docs.open_map_export_tab(node.id, (105.84, 32.43, 105.86, 32.44))
    second = docs.open_map_export_tab(node.id, None)

    assert first is second
    assert isinstance(docs.find_map_tab(node.id), OvitalMapPreviewTab)
    assert _keys(docs).count(preview_tab_key(node.id)) == 1
    assert _keys(docs).count(export_tab_key(node.id)) == 1
    assert docs.tabs.tabText(_keys(docs).index(export_tab_key(node.id))) == "现场.ovkml · 出图"
    assert session_for(node.id).viewport is None

    map_idx = _keys(docs).index(preview_tab_key(node.id))
    docs.close_tab_at(map_idx)

    assert preview_tab_key(node.id) not in _keys(docs)
    assert export_tab_key(node.id) not in _keys(docs)
    from fx.features.map.presentation.sheet_session import _SESSIONS

    assert node.id not in _SESSIONS


def test_close_all_tabs_keeps_navigation_panel(window: MainWindow) -> None:
    docs = window.document_area
    vfs = window.workspace.require_vfs()
    folder = vfs.create_folder(ROOT_NODE_ID, "关闭我")
    docs.open_folder_tab(folder.id)
    assert docs.tabs.count() == 2

    docs.close_all_tabs()

    assert docs.tabs.count() == 1
    assert docs.current_tab() is docs.tabs.widget(0)
