"""内容区两栏对照：拆栏、聚焦、移动标签、收回第二栏。"""

from __future__ import annotations

from PySide6.QtCore import QByteArray, QMimeData, QPointF, Qt
from PySide6.QtGui import QDropEvent
from PySide6.QtWidgets import QApplication, QLabel, QTabWidget, QWidget

from fx.ui.document_area_keys import TAB_KEY_NAVIGATION, TAB_KEY_PROPERTY
from fx.ui.document_tab_groups import TAB_MIME, DocumentTabGroups


def _labeled(text: str, key: str) -> QLabel:
    widget = QLabel(text)
    widget.setProperty(TAB_KEY_PROPERTY, key)
    return widget


def test_other_group_splits_horizontally_by_default(qapp: QApplication) -> None:  # noqa: ARG001
    """未指定方向时，「另一侧」应按左右拆开，与 VS Code 向右拆分一致。"""
    groups = DocumentTabGroups()
    other = groups.other_group(groups.primary)
    assert other is groups.secondary
    assert groups.splitter.orientation() == Qt.Orientation.Horizontal


def test_other_group_keeps_last_orientation_after_collapse(qapp: QApplication) -> None:  # noqa: ARG001
    """收回第二栏后再次拆开，应沿用上次的方向。"""
    groups = DocumentTabGroups()
    groups.split(Qt.Orientation.Vertical)
    groups.collapse_secondary_if_empty()
    groups.other_group(groups.primary)
    assert groups.splitter.orientation() == Qt.Orientation.Vertical


def test_split_groups_start_as_single_pane(qapp: QApplication) -> None:  # noqa: ARG001
    groups = DocumentTabGroups()
    assert groups.secondary is None
    assert groups.groups() == [groups.primary]
    groups.primary.addTab(QLabel("导航"), "导航")
    groups.primary.widget(0).setProperty(TAB_KEY_PROPERTY, TAB_KEY_NAVIGATION)
    assert groups.primary.count() == 1


def test_split_move_and_collapse(qapp: QApplication) -> None:  # noqa: ARG001
    groups = DocumentTabGroups()
    nav = _labeled("导航", TAB_KEY_NAVIGATION)
    groups.primary.addTab(nav, "导航")
    sheet = _labeled("表", "preview:sheet")
    groups.primary.addTab(sheet, "表")
    drawing = _labeled("图", "preview:cad")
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
    assert other.property("fx_group_focused") is True
    assert groups.primary.property("fx_group_focused") is False

    other.removeTab(0)
    groups.collapse_secondary_if_empty()
    assert groups.secondary is None
    assert groups.focused is groups.primary
    assert groups.splitter.count() == 1


def test_restore_split_state_keeps_orientation_without_empty_pane(qapp: QApplication) -> None:  # noqa: ARG001
    """启动时不恢复已打开文件，因此不留下空的第二栏，但要记住方向。"""
    groups = DocumentTabGroups()
    groups.restore_state(int(Qt.Orientation.Vertical.value), [200, 200], True)
    assert groups.secondary is None
    assert groups.splitter.orientation() == Qt.Orientation.Vertical
    groups.other_group(groups.primary)
    assert groups.secondary is not None
    assert groups.splitter.orientation() == Qt.Orientation.Vertical
    assert isinstance(groups.primary, QTabWidget)


def test_drop_on_secondary_tab_widget_requests_move(qapp: QApplication) -> None:  # noqa: ARG001
    """拖到另一栏的标签组上时，要把移动请求交给内容区。"""
    groups = DocumentTabGroups()
    sheet = _labeled("表", "preview:sheet")
    groups.primary.addTab(sheet, "表")
    other = groups.split(Qt.Orientation.Horizontal)
    moved: list[tuple[str, object]] = []
    groups.tab_move_requested.connect(lambda key, target: moved.append((key, target)))

    mime = QMimeData()
    mime.setData(TAB_MIME, QByteArray(b"preview:sheet"))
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


def test_drop_on_page_child_requests_move(qapp: QApplication) -> None:  # noqa: ARG001
    """拖到另一栏页面内部时，即使子控件自己处理拖放，也要能收下标签。"""
    groups = DocumentTabGroups()
    sheet = _labeled("表", "preview:sheet")
    groups.primary.addTab(sheet, "表")
    other = groups.split(Qt.Orientation.Horizontal)
    page = QWidget()
    page.setAcceptDrops(True)
    child = QLabel("画布", page)
    child.setAcceptDrops(True)
    other.addTab(page, "图")
    moved: list[tuple[str, object]] = []
    groups.tab_move_requested.connect(lambda key, target: moved.append((key, target)))

    mime = QMimeData()
    mime.setData(TAB_MIME, QByteArray(b"preview:sheet"))
    event = QDropEvent(
        QPointF(child.rect().center()),
        Qt.DropAction.MoveAction,
        mime,
        Qt.MouseButton.LeftButton,
        Qt.KeyboardModifier.NoModifier,
    )
    handled = groups.eventFilter(child, event)
    assert handled is True
    assert moved == [("preview:sheet", other)]


def test_clicking_page_focuses_its_group(qapp: QApplication) -> None:  # noqa: ARG001
    """点另一栏的内容区时，焦点栏要跟着过去。"""
    from PySide6.QtGui import QMouseEvent
    from PySide6.QtCore import QEvent

    groups = DocumentTabGroups()
    left = _labeled("左", "preview:left")
    groups.primary.addTab(left, "左")
    other = groups.split(Qt.Orientation.Horizontal)
    right = _labeled("右", "preview:right")
    other.addTab(right, "右")
    groups.set_focused(groups.primary)
    assert groups.focused is groups.primary

    event = QMouseEvent(
        QEvent.Type.MouseButtonPress,
        QPointF(4, 4),
        QPointF(4, 4),
        Qt.MouseButton.LeftButton,
        Qt.MouseButton.LeftButton,
        Qt.KeyboardModifier.NoModifier,
    )
    groups.eventFilter(right, event)
    assert groups.focused is other
    assert other.property("fx_group_focused") is True
    assert groups.primary.property("fx_group_focused") is False


def test_empty_secondary_shows_drop_hint(qapp: QApplication) -> None:  # noqa: ARG001
    groups = DocumentTabGroups()
    other = groups.split(Qt.Orientation.Horizontal)
    hint = other.findChild(QLabel)
    assert hint is not None
    assert hint.isHidden() is False
    assert "拖到这里" in hint.text()
    other.addTab(_labeled("表", "preview:sheet"), "表")
    groups._refresh_empty_hint()  # noqa: SLF001
    assert hint.isHidden() is True


def test_collapse_after_resplit_keeps_two_splitter_widgets(qapp: QApplication) -> None:  # noqa: ARG001
    """收回后再拆，分割条里只能有两栏，不能留下上次的空控件。"""
    groups = DocumentTabGroups()
    groups.primary.addTab(_labeled("表", "preview:sheet"), "表")
    other = groups.split(Qt.Orientation.Horizontal)
    widget = groups.primary.widget(0)
    groups.primary.removeTab(0)
    assert widget is not None
    other.addTab(widget, "表")
    other.removeTab(0)
    groups.collapse_secondary_if_empty()
    assert groups.splitter.count() == 1
    groups.split(Qt.Orientation.Vertical)
    assert groups.splitter.count() == 2
    assert groups.splitter.orientation() == Qt.Orientation.Vertical
