"""内容区分栏接到 DocumentAreaController：拆栏带走当前页、关栏、方向切换。"""

from __future__ import annotations

from collections.abc import Iterator
from pathlib import Path

import pytest
from PySide6.QtCore import Qt
from PySide6.QtWidgets import QApplication, QMainWindow

from fx.core.vfs.service import ROOT_NODE_ID
from fx.core.workspace.registry import AppPaths, WorkspaceRegistryService
from fx.core.workspace.session import WorkspaceSession
from fx.ui.action_registry import ActionRegistry
from fx.ui.components.status_bar import AppStatusBar
from fx.ui.document_area import DocumentAreaController
from fx.ui.document_area_deps import DocumentAreaDeps
from fx.ui.document_area_keys import TAB_KEY_NAVIGATION, folder_tab_key
from fx.ui.file_icon_registry import build_default_file_icon_registry
from fx.ui.generation_task_center import GenerationTaskCenter
from fx.ui.signals import AppSignals
from fx.ui.tabs import FolderBrowseTab, build_default_special_tab_registry
from fx.ui.welcome_tab import NavigationPanelTab


class _Host(QMainWindow):
    """只提供内容区打开文件夹页所需的宿主入口。"""

    def widget(self) -> QMainWindow:
        return self

    def open_tree_node(self, node_id: str) -> None:
        _ = node_id

    def open_node_in_other_pane(self, node_id: str) -> None:
        _ = node_id

    def open_node_with_system_default(self, node_id: str, **_kwargs: object) -> None:
        _ = node_id


@pytest.fixture
def docs(tmp_path: Path, qapp: QApplication) -> Iterator[DocumentAreaController]:  # noqa: ARG001
    paths = AppPaths(tmp_path / "appdata")
    registry = WorkspaceRegistryService(paths)
    session = WorkspaceSession(registry)
    session.open(registry.ensure_active_workspace("分栏控制器"))
    host = _Host()
    status = AppStatusBar(host)
    controller = DocumentAreaController(
        DocumentAreaDeps(
            host=host,  # type: ignore[arg-type]
            workspace=session,
            status_bar=status,
            signals=AppSignals(host),
            file_icons=build_default_file_icon_registry(),
            action_registry=ActionRegistry(),
            special_tabs=build_default_special_tab_registry(),
            task_center=GenerationTaskCenter(host, vfs_provider=session.vfs),
        )
    )
    try:
        yield controller
    finally:
        controller.close_all_tabs()
        session.close()
        host.deleteLater()


def _keys_in(group) -> list[object]:
    return [group.widget(i).property("fx_tab_key") for i in range(group.count())]


def test_split_horizontal_moves_current_page_to_new_pane(docs: DocumentAreaController) -> None:
    vfs = docs._workspace.require_vfs()  # noqa: SLF001
    folder = vfs.create_folder(ROOT_NODE_ID, "对照")
    docs.open_folder_tab(folder.id)
    current = docs.current_tab()
    docs.split_horizontal()

    groups = docs.tab_groups()
    assert len(groups) == 2
    assert docs._groups.splitter.orientation() == Qt.Orientation.Horizontal  # noqa: SLF001
    assert folder_tab_key(folder.id) not in _keys_in(groups[0])
    assert groups[1].currentWidget() is current
    assert docs.current_tab() is current
    assert isinstance(groups[0].widget(0), NavigationPanelTab)


def test_split_from_navigation_focuses_empty_other_pane(docs: DocumentAreaController) -> None:
    docs.focus_navigation_tab()
    docs.split_vertical()
    groups = docs.tab_groups()
    assert len(groups) == 2
    assert docs._groups.focused is groups[1]  # noqa: SLF001
    assert groups[1].count() == 0
    vfs = docs._workspace.require_vfs()  # noqa: SLF001
    folder = vfs.create_folder(ROOT_NODE_ID, "右侧")
    docs.open_folder_tab(folder.id)
    assert folder_tab_key(folder.id) in _keys_in(groups[1])


def test_toggle_orientation_and_close_split(docs: DocumentAreaController) -> None:
    vfs = docs._workspace.require_vfs()  # noqa: SLF001
    left = vfs.create_folder(ROOT_NODE_ID, "左")
    right = vfs.create_folder(ROOT_NODE_ID, "右")
    docs.open_folder_tab(left.id)
    docs.open_folder_tab(right.id)
    docs.split_horizontal()
    docs.toggle_split_orientation()
    assert docs._groups.splitter.orientation() == Qt.Orientation.Vertical  # noqa: SLF001

    docs.close_split()
    assert docs.tab_groups() == [docs.tabs]
    remaining = _keys_in(docs.tabs)
    assert folder_tab_key(left.id) in remaining
    assert folder_tab_key(right.id) in remaining
    assert remaining[0] == TAB_KEY_NAVIGATION


def test_open_same_node_in_other_pane_moves_existing_view(docs: DocumentAreaController) -> None:
    vfs = docs._workspace.require_vfs()  # noqa: SLF001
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
    assert isinstance(groups[1].currentWidget(), FolderBrowseTab)


def test_focus_shortcuts_switch_active_group(docs: DocumentAreaController) -> None:
    vfs = docs._workspace.require_vfs()  # noqa: SLF001
    folder = vfs.create_folder(ROOT_NODE_ID, "焦点")
    docs.open_folder_tab(folder.id)
    docs.split_horizontal()
    docs.focus_primary_group()
    assert docs._groups.focused is docs.tabs  # noqa: SLF001
    docs.focus_secondary_group()
    assert docs._groups.focused is docs.tab_groups()[1]  # noqa: SLF001
