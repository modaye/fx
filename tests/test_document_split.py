"""内容区两栏对照：拆栏、聚焦、移动标签、收回第二栏。"""

from __future__ import annotations

from PySide6.QtCore import Qt
from PySide6.QtWidgets import QApplication, QLabel, QTabWidget

from fx.ui.document_area_keys import TAB_KEY_NAVIGATION, TAB_KEY_PROPERTY
from fx.ui.document_tab_groups import DocumentTabGroups


def test_split_groups_start_as_single_pane(qapp: QApplication) -> None:  # noqa: ARG001
    groups = DocumentTabGroups()
    assert groups.secondary is None
    assert groups.groups() == [groups.primary]
    groups.primary.addTab(QLabel("导航"), "导航")
    groups.primary.widget(0).setProperty(TAB_KEY_PROPERTY, TAB_KEY_NAVIGATION)
    assert groups.primary.count() == 1


def test_split_move_and_collapse(qapp: QApplication) -> None:  # noqa: ARG001
    groups = DocumentTabGroups()
    nav = QLabel("导航")
    nav.setProperty(TAB_KEY_PROPERTY, TAB_KEY_NAVIGATION)
    groups.primary.addTab(nav, "导航")
    sheet = QLabel("表")
    sheet.setProperty(TAB_KEY_PROPERTY, "preview:sheet")
    groups.primary.addTab(sheet, "表")
    drawing = QLabel("图")
    drawing.setProperty(TAB_KEY_PROPERTY, "preview:cad")
    groups.primary.addTab(drawing, "图")

    other = groups.split(Qt.Orientation.Horizontal)
    assert groups.secondary is other
    index = groups.primary.indexOf(drawing)
    title = groups.primary.tabText(index)
    groups.primary.removeTab(index)
    other.addTab(drawing, title)
    other.setCurrentWidget(drawing)
    groups.set_focused(other)

    assert groups.primary.count() == 2
    assert other.count() == 1
    assert groups.focused.currentWidget() is drawing

    other.removeTab(0)
    groups.collapse_secondary_if_empty()
    assert groups.secondary is None
    assert groups.focused is groups.primary


def test_restore_split_state_keeps_orientation(qapp: QApplication) -> None:  # noqa: ARG001
    groups = DocumentTabGroups()
    groups.restore_state(int(Qt.Orientation.Vertical.value), [200, 200], True)
    assert groups.secondary is not None
    assert groups.splitter.orientation() == Qt.Orientation.Vertical
    state = groups.save_state()
    assert state["split"] is True
    assert isinstance(groups.primary, QTabWidget)
