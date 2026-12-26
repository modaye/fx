"""左侧目录树区域：单击防抖打开、展开折叠、定位与增量插入。

这些交互原先写在 ``MainWindow`` 里，只能靠手点验证；抽到
:class:`~fx.ui.tree_area.TreeAreaController` 后可以直接驱动视图信号做回归。
"""

from __future__ import annotations

from collections.abc import Iterator
from pathlib import Path

import pytest
from PySide6.QtCore import QModelIndex
from PySide6.QtWidgets import QSplitter

from fx.core.vfs.service import ROOT_NODE_ID
from fx.core.workspace.registry import AppPaths, WorkspaceRegistryService
from fx.ui.document_area import DocumentAreaController
from fx.ui.document_area_keys import TAB_KEY_PROPERTY, folder_tab_key
from fx.ui.main_window import MainWindow
from fx.ui.tree_area import TreeAreaController
from fx.ui.vfs_drop_tree_view import VfsDropTreeView

_DEBOUNCE_MS = 280


@pytest.fixture
def window(tmp_path: Path, qapp) -> Iterator[MainWindow]:  # noqa: ARG001
    app_paths = AppPaths(tmp_path / "appdata")
    registry = WorkspaceRegistryService(app_paths)
    main = MainWindow(app_paths, registry.ensure_active_workspace("树区域"))
    try:
        yield main
    finally:
        main.workspace.close()
        main.deleteLater()


@pytest.fixture
def area(window: MainWindow) -> TreeAreaController:
    return window.tree_area


def _tab_keys(docs: DocumentAreaController) -> list[object]:
    return [docs.tabs.widget(i).property(TAB_KEY_PROPERTY) for i in range(docs.tabs.count())]


def test_main_window_assembles_tree_area_left_of_document_area(window: MainWindow) -> None:
    splitter = window.centralWidget()
    assert isinstance(splitter, QSplitter)
    assert splitter.widget(0) is window.tree_area.view
    assert splitter.widget(1) is window.document_area.content_widget
    assert splitter.count() == 2


def test_tree_area_view_and_model_are_bound_to_the_workspace(
    area: TreeAreaController, window: MainWindow
) -> None:
    vfs = window.workspace.require_vfs()
    assert isinstance(area.view, VfsDropTreeView)
    assert area.model is not None
    assert area.model is area.view.model()
    assert area.model.rowCount(QModelIndex()) == len(vfs.list_children(ROOT_NODE_ID))
    assert area.view.dragDropMode() == VfsDropTreeView.DragDropMode.DragDrop


def test_single_click_on_folder_opens_browse_tab_after_debounce(
    area: TreeAreaController, window: MainWindow, qtbot
) -> None:
    """单击不立刻开页：防抖到点后才打开文件夹浏览 Tab。"""
    vfs = window.workspace.require_vfs()
    folder = vfs.create_folder(ROOT_NODE_ID, "方案")
    area.on_node_created(ROOT_NODE_ID, folder.id)
    docs = window.document_area

    area.view.clicked.emit(area.model.index_for_node_id(folder.id))
    assert docs.tabs.count() == 1
    qtbot.waitUntil(lambda: docs.tabs.count() == 2, timeout=3000)
    assert _tab_keys(docs)[1] == folder_tab_key(folder.id)


def test_second_click_replaces_the_pending_target(
    area: TreeAreaController, window: MainWindow, qtbot
) -> None:
    """连续单击只打开最后点中的行，挂起的 targets 不应堆积。"""
    vfs = window.workspace.require_vfs()
    first = vfs.create_folder(ROOT_NODE_ID, "甲")
    second = vfs.create_folder(ROOT_NODE_ID, "乙")
    area.on_node_created(ROOT_NODE_ID, first.id)
    area.on_node_created(ROOT_NODE_ID, second.id)
    docs = window.document_area

    area.view.clicked.emit(area.model.index_for_node_id(first.id))
    area.view.clicked.emit(area.model.index_for_node_id(second.id))

    qtbot.waitUntil(lambda: docs.tabs.count() == 2, timeout=3000)
    qtbot.wait(_DEBOUNCE_MS + 120)
    keys = _tab_keys(docs)
    assert folder_tab_key(first.id) not in keys
    assert keys[1] == folder_tab_key(second.id)


def test_double_click_cancels_the_pending_single_click_open(
    area: TreeAreaController, window: MainWindow, qtbot
) -> None:
    """双击会先取消挂起的单击，避免同一个节点开两次。

    现在所有类型都是单击即预览，双击走同一入口；因此双击只保留双击那一个 Tab，
    被取消的单击目标不会在防抖到期后再打开一次。
    """
    vfs = window.workspace.require_vfs()
    clicked = vfs.create_folder(ROOT_NODE_ID, "待取消")
    doubled = vfs.create_folder(ROOT_NODE_ID, "双击目标")
    area.on_node_created(ROOT_NODE_ID, clicked.id)
    area.on_node_created(ROOT_NODE_ID, doubled.id)
    docs = window.document_area

    area.view.clicked.emit(area.model.index_for_node_id(clicked.id))
    area.view.doubleClicked.emit(area.model.index_for_node_id(doubled.id))

    qtbot.wait(_DEBOUNCE_MS + 120)
    keys = _tab_keys(docs)
    assert folder_tab_key(clicked.id) not in keys, "被双击取消的单击不能再打开"
    assert folder_tab_key(doubled.id) in keys
    # 导航页恒占一个 Tab，所以「只开了双击这一个」是 2 而不是 1。
    assert docs.tabs.count() == 2


def test_expand_and_collapse_recursively_update_expanded_state(
    area: TreeAreaController, window: MainWindow, qapp
) -> None:
    vfs = window.workspace.require_vfs()
    folder = vfs.create_folder(ROOT_NODE_ID, "外层")
    child = vfs.create_folder(folder.id, "内层")
    area.on_node_created(ROOT_NODE_ID, folder.id)
    area.on_node_created(folder.id, child.id)

    assert not area.is_node_expanded(folder.id)
    area.expand_recursively(folder.id)
    for _ in range(10):
        qapp.processEvents()
    assert area.is_node_expanded(folder.id)
    assert area.is_node_expanded(child.id)

    area.collapse_recursively(folder.id)
    assert not area.is_node_expanded(folder.id)
    assert not area.is_node_expanded(child.id)


def test_root_expansion_uses_whole_tree_operations(
    area: TreeAreaController, window: MainWindow, qapp
) -> None:
    """虚拟根没有行索引：展开、折叠与状态判定走整树路径。"""
    vfs = window.workspace.require_vfs()
    folder = vfs.create_folder(ROOT_NODE_ID, "某目录")
    area.on_node_created(ROOT_NODE_ID, folder.id)
    for _ in range(5):
        qapp.processEvents()

    assert not area.is_node_expanded(ROOT_NODE_ID)
    area.expand_recursively(ROOT_NODE_ID)
    for _ in range(10):
        qapp.processEvents()
    assert area.is_node_expanded(ROOT_NODE_ID)
    area.collapse_recursively(ROOT_NODE_ID)
    assert not area.is_node_expanded(ROOT_NODE_ID)


def test_reveal_expands_ancestors_and_selects_without_opening(
    area: TreeAreaController, window: MainWindow, qapp
) -> None:
    vfs = window.workspace.require_vfs()
    parent = vfs.create_folder(ROOT_NODE_ID, "父目录")
    child = vfs.create_folder(parent.id, "子目录")
    area.on_node_created(ROOT_NODE_ID, parent.id)
    area.on_node_created(parent.id, child.id)
    docs = window.document_area

    area.reveal(child.id, open_node=False)
    for _ in range(10):
        qapp.processEvents()

    assert area.is_node_expanded(parent.id)
    rows = area.selected_rows()
    assert len(rows) == 1
    assert area.model.node_id_from_index(rows[0]) == child.id
    assert docs.tabs.count() == 1


def test_selected_rows_and_external_drop_target(
    area: TreeAreaController, window: MainWindow
) -> None:
    vfs = window.workspace.require_vfs()
    folder = vfs.create_folder(ROOT_NODE_ID, "落点")
    leaf = vfs.create_file(folder.id, "a.txt", b"x")
    area.on_node_created(ROOT_NODE_ID, folder.id)
    area.on_node_created(folder.id, leaf.id)
    model = area.model
    assert model is not None

    folder_idx = model.index_for_node_id(folder.id)
    assert model.rowCount(folder_idx) == 1
    leaf_idx = model.index_for_node_id(leaf.id)
    area.view.setCurrentIndex(leaf_idx)
    assert model.node_id_from_index(window.selected_tree_rows()[0]) == leaf.id
    assert area.folder_id_for_external_drop(leaf_idx) == folder.id
    assert area.folder_id_for_external_drop(QModelIndex()) == ROOT_NODE_ID


def test_node_deleted_clears_selection_and_closes_related_tab(
    area: TreeAreaController, window: MainWindow, qtbot
) -> None:
    vfs = window.workspace.require_vfs()
    folder = vfs.create_folder(ROOT_NODE_ID, "要删的目录")
    area.on_node_created(ROOT_NODE_ID, folder.id)
    docs = window.document_area
    area.reveal(folder.id, open_node=True)
    assert docs.tabs.count() == 2

    subtree = vfs.subtree_node_ids(folder.id)
    row = area.model.index_for_node_id(folder.id).row()
    vfs.delete_subtree(folder.id)
    area.on_node_deleted(ROOT_NODE_ID, folder.id, row, subtree)
    for _ in range(10):
        qtbot.wait(5)

    assert area.model.rowCount(QModelIndex()) == 0
    assert area.selected_rows() == []
    assert folder_tab_key(folder.id) not in _tab_keys(docs)


__all__: list[str] = []
