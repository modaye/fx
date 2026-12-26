"""内容区标签组：默认一栏，可拆成左右或上下两栏。"""

from __future__ import annotations

from collections.abc import Iterator

from PySide6.QtCore import QByteArray, Qt, Signal
from PySide6.QtWidgets import QSplitter, QTabWidget, QWidget

_TAB_MIME = "application/x-fx-tab-key"


class DocumentTabGroups(QWidget):
    """
    持有最多两组 ``QTabWidget``。

    默认只有主栏。拆栏后第二栏可接收从另一栏拖来的标签。导航页始终留在主栏。
    """

    focus_changed = Signal()
    close_requested = Signal(object, int)
    tab_move_requested = Signal(str, object)

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._splitter = QSplitter(Qt.Orientation.Vertical, self)
        self._primary = self._make_tabs(primary=True)
        self._secondary: QTabWidget | None = None
        self._focused = self._primary
        self._splitter.addWidget(self._primary)
        layout_widget = self._splitter
        from PySide6.QtWidgets import QVBoxLayout

        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.addWidget(layout_widget)
        self.setMinimumWidth(320)

    def _make_tabs(self, *, primary: bool) -> QTabWidget:
        tabs = QTabWidget()
        tabs.setMinimumWidth(240)
        tabs.setTabsClosable(True)
        tabs.tabBar().setMovable(True)
        tabs.tabCloseRequested.connect(lambda idx, group=tabs: self.close_requested.emit(group, idx))
        tabs.currentChanged.connect(lambda _idx, group=tabs: self._on_current_changed(group))
        tabs.installEventFilter(self)
        tabs.tabBar().installEventFilter(self)
        tabs.setAcceptDrops(True)
        tabs.tabBar().setAcceptDrops(True)
        if primary:
            tabs.setProperty("fx_primary_tabs", True)
        return tabs

    def eventFilter(self, watched: object, event: object) -> bool:  # noqa: N802
        from PySide6.QtCore import QEvent
        from PySide6.QtGui import QDrag, QDropEvent, QMouseEvent
        from PySide6.QtCore import QMimeData

        if event.type() in {
            QEvent.Type.DragEnter,
            QEvent.Type.DragMove,
            QEvent.Type.Drop,
        }:
            mime = event.mimeData() if hasattr(event, "mimeData") else None
            if mime is not None and mime.hasFormat(_TAB_MIME):
                event.acceptProposedAction()
                if event.type() == QEvent.Type.Drop and isinstance(event, QDropEvent):
                    key = bytes(mime.data(_TAB_MIME)).decode("utf-8")
                    group = self._group_for_watched(watched)
                    target = group or self._focused
                    self.tab_move_requested.emit(key, target)
                return True
        if isinstance(event, QMouseEvent) and event.type() == QEvent.Type.MouseButtonPress:
            group = self._group_for_bar(watched)
            if group is not None:
                self.set_focused(group)
        if isinstance(event, QMouseEvent) and event.type() == QEvent.Type.MouseMove:
            group = self._group_for_bar(watched)
            if group is not None and event.buttons() & Qt.MouseButton.LeftButton:
                bar = group.tabBar()
                if not bar.rect().contains(event.position().toPoint()):
                    index = bar.currentIndex()
                    widget = group.widget(index) if index >= 0 else None
                    key = widget.property("fx_tab_key") if widget is not None else None
                    if isinstance(key, str) and key != "fx_navigation_panel":
                        mime = QMimeData()
                        mime.setData(_TAB_MIME, QByteArray(key.encode("utf-8")))
                        drag = QDrag(group)
                        drag.setMimeData(mime)
                        drag.exec(Qt.DropAction.MoveAction)
                        return True
        return super().eventFilter(watched, event)

    def dragEnterEvent(self, event) -> None:  # noqa: N802
        if event.mimeData().hasFormat(_TAB_MIME):
            event.acceptProposedAction()
            return
        super().dragEnterEvent(event)

    def dropEvent(self, event) -> None:  # noqa: N802
        if not event.mimeData().hasFormat(_TAB_MIME):
            super().dropEvent(event)
            return
        key = bytes(event.mimeData().data(_TAB_MIME)).decode("utf-8")
        target = self._group_at(event.position().toPoint()) or self._focused
        self.tab_move_requested.emit(key, target)
        event.acceptProposedAction()

    def _group_for_bar(self, watched: object) -> QTabWidget | None:
        for group in self.groups():
            if watched is group.tabBar():
                return group
        return None

    def _group_for_watched(self, watched: object) -> QTabWidget | None:
        """拖放落在标签组或它的标签栏上时，返回对应的那一栏。"""
        for group in self.groups():
            if watched is group or watched is group.tabBar():
                return group
        return None

    def _group_at(self, pos) -> QTabWidget | None:
        widget = self.childAt(pos)
        while widget is not None:
            if isinstance(widget, QTabWidget):
                return widget
            widget = widget.parentWidget()
        return None

    def _on_current_changed(self, group: QTabWidget) -> None:
        self.set_focused(group)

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
            return
        self._focused = group
        self.focus_changed.emit()

    def split(self, orientation: Qt.Orientation) -> QTabWidget:
        """拆出第二栏。已经是两栏时只改方向。"""
        self._splitter.setOrientation(orientation)
        if self._secondary is None:
            self._secondary = self._make_tabs(primary=False)
            self._splitter.addWidget(self._secondary)
            self._splitter.setSizes([1, 1])
        return self._secondary

    def collapse_secondary_if_empty(self) -> None:
        """第二栏没有内容页时收回成一栏。"""
        if self._secondary is None:
            return
        if self._secondary.count() > 0:
            return
        self._splitter.replaceWidget(1, QWidget())
        self._secondary.deleteLater()
        self._secondary = None
        self._focused = self._primary
        self.focus_changed.emit()

    def other_group(self, group: QTabWidget) -> QTabWidget:
        """返回另一栏；还没拆栏时按当前方向拆开，默认上下。"""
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
        if split:
            self.split(Qt.Orientation(orientation))
            if sizes:
                self._splitter.setSizes(sizes)
        else:
            self._splitter.setOrientation(Qt.Orientation(orientation))
