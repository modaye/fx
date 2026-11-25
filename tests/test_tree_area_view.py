"""左侧树视图配置：拖放、选择、缩进与展开行为。

只验证 :func:`build_tree_area_view` 的静态配置，不挂模型。
"""

from __future__ import annotations

from types import SimpleNamespace

from PySide6.QtCore import Qt
from PySide6.QtWidgets import QTreeView, QWidget

from fx.ui.tree_area_view import build_tree_area_view
from fx.ui.vfs_drop_tree_view import VfsDropTreeView


def test_builds_configured_drop_tree_view(qtbot) -> None:  # noqa: ANN001
    parent = QWidget()
    qtbot.addWidget(parent)

    view = build_tree_area_view(SimpleNamespace(), parent)  # type: ignore[arg-type]

    assert isinstance(view, VfsDropTreeView)
    assert view.parent() is parent
    assert not view.isHeaderHidden()
    assert view.selectionMode() == QTreeView.SelectionMode.ExtendedSelection
    assert view.dragEnabled()
    assert view.acceptDrops()
    assert view.showDropIndicator()
    assert view.dragDropMode() == QTreeView.DragDropMode.DragDrop
    assert view.defaultDropAction() == Qt.DropAction.MoveAction
    assert view.iconSize().width() == 20
    assert view.iconSize().height() == 20
    assert view.alternatingRowColors()
    assert view.uniformRowHeights()
    assert not view.isAnimated()
    assert view.indentation() == 16
    assert not view.expandsOnDoubleClick()
    assert view.minimumWidth() == 260
