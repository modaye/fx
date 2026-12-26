"""内容区标签组：默认一栏，可拆成左右或上下两栏。"""

from __future__ import annotations

from collections.abc import Iterator

from PySide6.QtCore import QByteArray, QEvent, QMimeData, QPoint, Qt, Signal
from PySide6.QtGui import QDrag, QDropEvent, QFocusEvent, QMouseEvent
from PySide6.QtWidgets import (
    QApplication,
    QLabel,
    QMenu,
    QSplitter,
    QTabWidget,
    QVBoxLayout,
    QWidget,
)

TAB_MIME = "application/x-fx-tab-key"
"""跨栏拖动标签时使用的 MIME 类型。"""

_NAVIGATION_KEY = "fx_navigation_panel"
_FOCUSED_PROPERTY = "fx_group_focused"
_EMPTY_HINT = "把标签拖到这里，或从左侧打开文件"


class DocumentTabGroups(QWidget):
    """
    持有最多两组 ``QTabWidget``。

    默认只有主栏。拆栏后第二栏可接收从另一栏拖来的标签。导航页始终留在主栏。
    焦点栏会画出强调边，便于看出当前操作落在哪一组。
    """

    focus_changed = Signal()
    close_requested = Signal(object, int)
    tab_move_requested = Signal(str, object)
    split_requested = Signal(object)
    move_to_other_requested = Signal(object)
    close_split_requested = Signal()
    toggle_orientation_requested = Signal()

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._splitter = QSplitter(Qt.Orientation.Horizontal, self)
        self._splitter.setChildrenCollapsible(False)
        self._secondary: QTabWidget | None = None
        self._empty_hint: QLabel | None = None
        self._primary = self._make_tabs(primary=True)
        self._focused = self._primary
        self._drag_group: QTabWidget | None = None
        self._drag_index = -1
        self._press_pos = QPoint()
        self._pending_sizes: list[int] = []
        self._splitter.addWidget(self._primary)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.addWidget(self._splitter)
        self.setMinimumWidth(320)
        self.setAcceptDrops(True)
        app = QApplication.instance()
        if app is not None:
            app.focusChanged.connect(self._on_app_focus_changed)
            self.destroyed.connect(self._disconnect_app_focus)
        self._refresh_focus_chrome()

    def _disconnect_app_focus(self) -> None:
        app = QApplication.instance()
        if app is None:
            return
        try:
            app.focusChanged.disconnect(self._on_app_focus_changed)
        except (RuntimeError, TypeError):
            return

    def _make_tabs(self, *, primary: bool) -> QTabWidget:
        tabs = QTabWidget()
        tabs.setMinimumWidth(240)
        tabs.setTabsClosable(True)
        tabs.tabBar().setMovable(True)
        tabs.tabCloseRequested.connect(lambda idx, group=tabs: self.close_requested.emit(group, idx))
        tabs.currentChanged.connect(lambda _idx, group=tabs: self._on_current_changed(group))
        tabs.tabBar().setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
        tabs.tabBar().customContextMenuRequested.connect(
            lambda pos, group=tabs: self._show_tab_menu(group, pos)
        )
        self._watch_widget_tree(tabs)
        tabs.setAcceptDrops(True)
        tabs.tabBar().setAcceptDrops(True)
        if primary:
            tabs.setProperty("fx_primary_tabs", True)
        tabs.setProperty(_FOCUSED_PROPERTY, True)
        return tabs

    def eventFilter(self, watched: object, event: object) -> bool:  # noqa: N802
        if not hasattr(self, "_secondary"):
            return False
        if isinstance(event, QEvent) and event.type() == QEvent.Type.ChildAdded:
            child = event.child()
            if isinstance(child, QWidget):
                self._watch_widget_tree(child)
        if self._handle_tab_drag_event(watched, event):
            return True
        if isinstance(event, QMouseEvent) and event.type() == QEvent.Type.MouseButtonPress:
            group = self._group_containing(watched)
            if group is not None:
                self.set_focused(group)
            bar_group = self._group_for_bar(watched)
            if bar_group is not None:
                self._drag_group = bar_group
                self._drag_index = bar_group.tabBar().tabAt(event.position().toPoint())
                self._press_pos = event.position().toPoint()
        if isinstance(event, QFocusEvent) and event.type() == QEvent.Type.FocusIn:
            group = self._group_containing(watched)
            if group is not None:
                self.set_focused(group)
        if (
            isinstance(event, QMouseEvent)
            and event.type() == QEvent.Type.MouseMove
            and self._should_start_cross_pane_drag(watched, event)
        ):
            self._start_cross_pane_drag()
            return True
        if (
            self._secondary is not None
            and watched is self._secondary
            and isinstance(event, QEvent)
            and event.type() == QEvent.Type.Resize
        ):
            self._layout_empty_hint()
        return super().eventFilter(watched, event)

    def dragEnterEvent(self, event) -> None:  # noqa: N802
        if event.mimeData().hasFormat(TAB_MIME):
            event.acceptProposedAction()
            return
        super().dragEnterEvent(event)

    def dropEvent(self, event) -> None:  # noqa: N802
        if not event.mimeData().hasFormat(TAB_MIME):
            super().dropEvent(event)
            return
        self._emit_tab_move(event.mimeData(), self._group_at(event.position().toPoint()) or self._focused)
        event.acceptProposedAction()

    def _handle_tab_drag_event(self, watched: object, event: object) -> bool:
        """标签拖到某一栏或其子控件上时，由标签组接管，避免被画布等控件吃掉。"""
        if not isinstance(event, QEvent):
            return False
        if event.type() not in {
            QEvent.Type.DragEnter,
            QEvent.Type.DragMove,
            QEvent.Type.Drop,
        }:
            return False
        mime = event.mimeData() if hasattr(event, "mimeData") else None
        if mime is None or not mime.hasFormat(TAB_MIME):
            return False
        event.acceptProposedAction()
        if event.type() == QEvent.Type.Drop and isinstance(event, QDropEvent):
            group = self._group_containing(watched) or self._focused
            self._emit_tab_move(mime, group)
        return True

    def _emit_tab_move(self, mime: QMimeData, target: QTabWidget) -> None:
        key = bytes(mime.data(TAB_MIME)).decode("utf-8")
        self.tab_move_requested.emit(key, target)

    def _should_start_cross_pane_drag(self, watched: object, event: QMouseEvent) -> bool:
        group = self._group_for_bar(watched)
        if group is None or not (event.buttons() & Qt.MouseButton.LeftButton):
            return False
        if self._drag_group is not group or self._drag_index < 0:
            return False
        bar = group.tabBar()
        if bar.rect().contains(event.position().toPoint()):
            return False
        return (event.position().toPoint() - self._press_pos).manhattanLength() >= QApplication.startDragDistance()

    def _start_cross_pane_drag(self) -> None:
        group = self._drag_group
        index = self._drag_index
        self._drag_group = None
        self._drag_index = -1
        if group is None or index < 0:
            return
        widget = group.widget(index)
        key = widget.property("fx_tab_key") if widget is not None else None
        if not isinstance(key, str) or key == _NAVIGATION_KEY:
            return
        mime = QMimeData()
        mime.setData(TAB_MIME, QByteArray(key.encode("utf-8")))
        drag = QDrag(group)
        drag.setMimeData(mime)
        drag.exec(Qt.DropAction.MoveAction)

    def _show_tab_menu(self, group: QTabWidget, pos: QPoint) -> None:
        index = group.tabBar().tabAt(pos)
        menu = QMenu(self)
        widget = group.widget(index) if index >= 0 else None
        key = widget.property("fx_tab_key") if widget is not None else None
        is_navigation = key == _NAVIGATION_KEY
        if index >= 0:
            group.setCurrentIndex(index)
            self.set_focused(group)
        if index >= 0 and not is_navigation:
            close_action = menu.addAction("关闭")
            close_action.triggered.connect(lambda: self.close_requested.emit(group, index))
            move_action = menu.addAction("移到另一侧")
            move_action.triggered.connect(lambda: self.move_to_other_requested.emit(widget))
            menu.addSeparator()
        split_right = menu.addAction("左右分栏")
        split_right.triggered.connect(lambda: self.split_requested.emit(Qt.Orientation.Horizontal))
        split_down = menu.addAction("上下分栏")
        split_down.triggered.connect(lambda: self.split_requested.emit(Qt.Orientation.Vertical))
        if self._secondary is not None:
            toggle_action = menu.addAction("切换分栏方向")
            toggle_action.triggered.connect(self.toggle_orientation_requested.emit)
            close_split = menu.addAction("关闭分栏")
            close_split.triggered.connect(self.close_split_requested.emit)
        menu.exec(group.tabBar().mapToGlobal(pos))

    def _group_for_bar(self, watched: object) -> QTabWidget | None:
        for group in self.groups():
            if watched is group.tabBar():
                return group
        return None

    def _group_containing(self, watched: object) -> QTabWidget | None:
        """控件属于哪一栏；拖放和点击内容区时用来定位目标组。"""
        if not isinstance(watched, QWidget):
            return None
        widget: QWidget | None = watched
        while widget is not None:
            if isinstance(widget, QTabWidget) and widget in self.groups():
                return widget
            widget = widget.parentWidget()
        return None

    def _group_at(self, pos) -> QTabWidget | None:
        widget = self.childAt(pos)
        return self._group_containing(widget)

    def _watch_widget_tree(self, widget: QWidget) -> None:
        widget.installEventFilter(self)
        for child in widget.findChildren(QWidget):
            child.installEventFilter(self)

    def _on_current_changed(self, group: QTabWidget) -> None:
        current = group.currentWidget()
        if current is not None:
            self._watch_widget_tree(current)
        self.set_focused(group)
        self._refresh_empty_hint()

    def _on_app_focus_changed(self, _old: QWidget | None, now: QWidget | None) -> None:
        group = self._group_containing(now)
        if group is not None:
            self.set_focused(group)

    def _refresh_focus_chrome(self) -> None:
        split = self._secondary is not None
        for group in self.groups():
            focused = (not split) or group is self._focused
            group.setProperty(_FOCUSED_PROPERTY, focused)
            style = group.style()
            style.unpolish(group)
            style.polish(group)
            group.tabBar().update()
            group.update()

    def _ensure_empty_hint(self) -> None:
        if self._secondary is None:
            return
        if self._empty_hint is None:
            hint = QLabel(_EMPTY_HINT, self._secondary)
            hint.setAlignment(Qt.AlignmentFlag.AlignCenter)
            hint.setStyleSheet("color: #9E9E9E; background: transparent; font-size: 13px;")
            hint.setAcceptDrops(True)
            self._watch_widget_tree(hint)
            self._empty_hint = hint
        self._layout_empty_hint()
        self._refresh_empty_hint()

    def _layout_empty_hint(self) -> None:
        if self._empty_hint is None or self._secondary is None:
            return
        self._empty_hint.setGeometry(self._secondary.rect())
        self._empty_hint.raise_()

    def _refresh_empty_hint(self) -> None:
        if self._empty_hint is None or self._secondary is None:
            return
        self._empty_hint.setVisible(self._secondary.count() == 0)

    @property
    def splitter(self) -> QSplitter:
        return self._splitter

    @property
    def primary(self) -> QTabWidget:
        return self._primary

    @property
    def secondary(self) -> QTabWidget | None:
        return self._secondary

    @property
    def focused(self) -> QTabWidget:
        return self._focused

    def groups(self) -> list[QTabWidget]:
        if self._secondary is None:
            return [self._primary]
        return [self._primary, self._secondary]

    def set_focused(self, group: QTabWidget) -> None:
        if group not in self.groups():
            return
        if self._focused is group:
            self._refresh_focus_chrome()
            return
        self._focused = group
        self._refresh_focus_chrome()
        self.focus_changed.emit()

    def split(self, orientation: Qt.Orientation) -> QTabWidget:
        """拆出第二栏。已经是两栏时只改方向。"""
        self._splitter.setOrientation(orientation)
        if self._secondary is None:
            self._secondary = self._make_tabs(primary=False)
            self._splitter.addWidget(self._secondary)
            if self._pending_sizes:
                self._splitter.setSizes(self._pending_sizes)
            else:
                self._splitter.setSizes([1, 1])
            self._ensure_empty_hint()
            self.set_focused(self._secondary)
        else:
            self._refresh_focus_chrome()
        return self._secondary

    def collapse_secondary_if_empty(self) -> None:
        """第二栏没有内容页时收回成一栏。"""
        if self._secondary is None:
            return
        if self._secondary.count() > 0:
            self._refresh_empty_hint()
            return
        secondary = self._secondary
        self._secondary = None
        if self._empty_hint is not None:
            self._empty_hint.deleteLater()
            self._empty_hint = None
        secondary.hide()
        secondary.setParent(None)
        secondary.deleteLater()
        self._focused = self._primary
        self._refresh_focus_chrome()
        self.focus_changed.emit()

    def other_group(self, group: QTabWidget) -> QTabWidget:
        """返回另一栏；还没拆栏时按当前方向拆开，默认左右。"""
        if self._secondary is None:
            self.split(self._splitter.orientation())
        assert self._secondary is not None
        return self._secondary if group is self._primary else self._primary

    def find_group(self, widget: QWidget) -> QTabWidget | None:
        for group in self.groups():
            if group.indexOf(widget) >= 0:
                return group
        return None

    def iter_widgets(self) -> Iterator[tuple[QTabWidget, int, QWidget]]:
        for group in self.groups():
            for index in range(group.count()):
                widget = group.widget(index)
                if widget is not None:
                    yield group, index, widget

    def save_state(self) -> dict[str, object]:
        return {
            "orientation": int(self._splitter.orientation().value),
            "sizes": self._splitter.sizes(),
            "split": self._secondary is not None,
        }

    def restore_state(self, orientation: int, sizes: list[int], split: bool) -> None:
        """
        恢复分栏方向和比例。

        启动时不恢复已打开文件，因此即使上次是两栏，也先保持单栏，避免出现空的第二栏。
        下次拆栏时沿用记下的方向和比例。
        """
        _ = split
        self._pending_sizes = list(sizes)
        try:
            self._splitter.setOrientation(Qt.Orientation(orientation))
        except ValueError:
            self._splitter.setOrientation(Qt.Orientation.Horizontal)
