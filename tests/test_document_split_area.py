"""内容区分栏接到 DocumentAreaController 后的打开、移动、关闭与删除。"""

from __future__ import annotations

from collections.abc import Iterator
from pathlib import Path

import pytest

from fx.core.vfs.service import ROOT_NODE_ID
from fx.core.workspace.registry import AppPaths, WorkspaceRegistryService
from fx.ui.document_area_keys import TAB_KEY_NAVIGATION, folder_tab_key
from fx.ui.main_window import MainWindow
from fx.ui.tabs import FolderBrowseTab
from fx.ui.welcome_tab import NavigationPanelTab


@pytest.fixture
def window(tmp_path: Path, qapp) -> Iterator[MainWindow]:  # noqa: ARG001
    app_paths = AppPaths(tmp_path / "appdata")
    registry = WorkspaceRegistryService(app_paths)
    main = MainWindow(app_paths, registry.ensure_active_workspace("分栏内容区"))
    try:
        yield main
    finally:
        main.document_area.close_all_tabs()
        main.workspace.close()
        main.deleteLater()


def _keys_in(group) -> list[object]:
    return [group.widget(i).property("fx_tab_key") for i in range(group.count())]


def test_open_different_folders_in_two_panes(window: MainWindow) -> None:
    docs = window.document_area
    vfs = window.workspace.require_vfs()
    left = vfs.create_folder(ROOT_NODE_ID, "左")
    right = vfs.create_folder(ROOT_NODE_ID, "右")

    docs.open_folder_tab(left.id)
    docs.open_node_in_other_pane(right.id)

    groups = docs.tab_groups()
    assert len(groups) == 2
    assert folder_tab_key(left.id) in _keys_in(groups[0])
    assert folder_tab_key(right.id) in _keys_in(groups[1])
    assert isinstance(groups[1].currentWidget(), FolderBrowseTab)
    from PySide6.QtCore import Qt

    assert docs._groups.splitter.orientation() == Qt.Orientation.Horizontal  # noqa: SLF001


def test_open_same_node_in_other_pane_moves_existing_view(window: MainWindow) -> None:
    docs = window.document_area
    vfs = window.workspace.require_vfs()
    folder = vfs.create_folder(ROOT_NODE_ID, "同一份")

    docs.open_folder_tab(folder.id)
    first = docs.tabs.widget(1)
    docs.open_node_in_other_pane(folder.id)

    groups = docs.tab_groups()
    assert len(groups) == 2
    assert folder_tab_key(folder.id) not in _keys_in(groups[0])
    assert groups[1].currentWidget() is first
    docs.open_folder_tab(folder.id)
    assert groups[1].currentWidget() is first


def test_navigation_tab_stays_on_primary_pane(window: MainWindow) -> None:
    docs = window.document_area
    docs.split_horizontal()
    docs.move_tab_to_other_pane(docs.tabs.widget(0))
    assert isinstance(docs.tabs.widget(0), NavigationPanelTab)
    assert docs.tabs.widget(0).property("fx_tab_key") == TAB_KEY_NAVIGATION


def test_closing_last_secondary_tab_collapses_split(window: MainWindow) -> None:
    docs = window.document_area
    vfs = window.workspace.require_vfs()
    folder = vfs.create_folder(ROOT_NODE_ID, "对照")
    docs.open_node_in_other_pane(folder.id)
    secondary = docs.tab_groups()[1]
    assert secondary.count() == 1

    assert docs._close_tab_in(secondary, 0) is True
    assert docs.tab_groups() == [docs.tabs]


def test_deleted_node_closes_tab_on_secondary_pane(window: MainWindow) -> None:
    docs = window.document_area
    vfs = window.workspace.require_vfs()
    folder = vfs.create_folder(ROOT_NODE_ID, "将删")
    docs.open_node_in_other_pane(folder.id)
    assert folder_tab_key(folder.id) in _keys_in(docs.tab_groups()[1])

    docs.close_tabs_for_deleted_nodes(frozenset({folder.id}))
    remaining = [
        key
        for group in docs.tab_groups()
        for key in _keys_in(group)
    ]
    assert folder_tab_key(folder.id) not in remaining


def test_reset_clears_both_panes(window: MainWindow) -> None:
    docs = window.document_area
    vfs = window.workspace.require_vfs()
    left = vfs.create_folder(ROOT_NODE_ID, "左")
    right = vfs.create_folder(ROOT_NODE_ID, "右")
    docs.open_folder_tab(left.id)
    docs.open_node_in_other_pane(right.id)

    assert docs.reset() is True
    assert docs.tab_groups() == [docs.tabs]
    assert docs.tabs.count() == 1
    assert docs.tabs.widget(0).property("fx_tab_key") == TAB_KEY_NAVIGATION
