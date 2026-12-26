"""内容区两栏对照：拆栏、聚焦、移动标签、收回第二栏。"""

from __future__ import annotations

from PySide6.QtCore import Qt
from PySide6.QtWidgets import QApplication, QLabel, QTabWidget

from fx.ui.document_area_keys import TAB_KEY_NAVIGATION, TAB_KEY_PROPERTY
from fx.ui.document_tab_groups import DocumentTabGroups


def test_other_group_splits_vertically_by_default(qapp: QApplication) -> None:  # noqa: ARG001
    """未指定方向时，「另一侧」应按上下拆开，而不是固定左右。"""
    groups = DocumentTabGroups()
    other = groups.other_group(groups.primary)
    assert other is groups.secondary
    assert groups.splitter.orientation() == Qt.Orientation.Vertical


def test_other_group_keeps_last_orientation_after_collapse(qapp: QApplication) -> None:  # noqa: ARG001
    """收回第二栏后再次拆开，应沿用上次的方向。"""
    groups = DocumentTabGroups()
    groups.split(Qt.Orientation.Horizontal)
    groups.collapse_secondary_if_empty()
    groups.other_group(groups.primary)
    assert groups.splitter.orientation() == Qt.Orientation.Horizontal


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


def test_drop_on_secondary_tab_widget_requests_move(qapp: QApplication) -> None:  # noqa: ARG001
    """拖到另一栏的标签组上时，要把移动请求交给内容区。"""
    from PySide6.QtCore import QByteArray, QMimeData, QPointF
    from PySide6.QtGui import QDropEvent

    groups = DocumentTabGroups()
    sheet = QLabel("表")
    sheet.setProperty(TAB_KEY_PROPERTY, "preview:sheet")
    groups.primary.addTab(sheet, "表")
    other = groups.split(Qt.Orientation.Horizontal)
    moved: list[tuple[str, object]] = []
    groups.tab_move_requested.connect(lambda key, target: moved.append((key, target)))

    mime = QMimeData()
    mime.setData("application/x-fx-tab-key", QByteArray(b"preview:sheet"))
    event = QDropEvent(
        QPointF(other.rect().center()),
        Qt.DropAction.MoveAction,
        mime,
        Qt.MouseButton.LeftButton,
        Qt.KeyboardModifier.NoModifier,
    )
    handled = groups.eventFilter(other, event)
    assert handled is True
    assert moved == [("preview:sheet", other)]
