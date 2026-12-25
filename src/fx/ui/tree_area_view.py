"""左侧目录树的视图配置：拖放模式、选择行为、缩进与分支展开样式。

只做 ``VfsDropTreeView`` 的构造与样式设置，交互逻辑由
:class:`~fx.ui.tree_area.TreeAreaController` 及其协作者负责。
"""

from __future__ import annotations

from PySide6.QtCore import QSize, Qt
from PySide6.QtWidgets import QTreeView, QWidget

from fx.presentation.ports.host import HostShell
from fx.ui.theme import tree_branch_expander_stylesheet
from fx.ui.vfs_drop_tree_view import VfsDropTreeView

__all__ = ["build_tree_area_view"]


def build_tree_area_view(host: HostShell, parent: QWidget) -> VfsDropTreeView:
    """按既定配置创建左侧树控件（尚未挂模型）。"""
    view = VfsDropTreeView(host, parent)
    view.setHeaderHidden(False)
    view.setSelectionMode(QTreeView.SelectionMode.ExtendedSelection)
    view.setDragEnabled(True)
    view.setAcceptDrops(True)
    view.setDropIndicatorShown(True)
    view.setDragDropMode(QTreeView.DragDropMode.DragDrop)
    view.setDefaultDropAction(Qt.DropAction.MoveAction)
    view.setIconSize(QSize(20, 20))
    view.setAlternatingRowColors(True)
    view.setUniformRowHeights(True)
    view.setAnimated(False)
    view.setIndentation(16)
    view.setExpandsOnDoubleClick(False)
    view.setMinimumWidth(260)
    branch_qss = tree_branch_expander_stylesheet()
    if branch_qss:
        view.setStyleSheet(branch_qss)
    return view
