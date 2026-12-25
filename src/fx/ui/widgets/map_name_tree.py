"""地图页和出图页共用的名称树。

列项目对象、设施和手绘线条，用来定位，并开关这些对象。
周边线路、河流、地名的画出和写名在图层表同一行里勾选。
"""

from __future__ import annotations

from collections.abc import Callable, Sequence

from PySide6.QtCore import QSize, Qt, Signal
from PySide6.QtGui import QBrush, QIcon
from PySide6.QtWidgets import QLabel, QMenu, QTreeWidget, QTreeWidgetItem, QVBoxLayout, QWidget

from fx.features.map.infrastructure.map_annotations.model import LineAnnotation, PinAnnotation
from fx.features.map.infrastructure.map_export.name_visibility import (
    KEY_DRAWN_LINES,
    KEY_MASTER,
    KEY_PINS,
    KEY_PROJECT,
    KEY_TOWERS,
    NameVisibility,
    drawn_line_key,
    folder_key,
    folder_prefixes,
    is_point_only,
    pin_key,
    project_feature_key,
)
from fx.features.map.infrastructure.ovital.model import GeometryKind, MapDocument, MapFeature
from fx.ui.icons import Icons
from fx.ui.map_sheet_session import MapSheetSession
from fx.ui.theme import tree_branch_expander_stylesheet

__all__ = ["MapNameTree"]

_ROLE_ID = Qt.ItemDataRole.UserRole
_ROLE_KIND = Qt.ItemDataRole.UserRole + 1
_ROLE_KEY = Qt.ItemDataRole.UserRole + 2


class MapNameTree(QWidget):
    """带三态勾选的名称树。两页各放一棵，状态都写进同一份会话。"""

    feature_activated = Signal(str)
    """选中一个项目对象。地图页用来在画布上定位。"""

    feature_focused = Signal(str)
    """双击一个项目对象。地图页用来把视野移过去。"""

    pin_label_changed = Signal(str, bool)
    """某一枚设施的名称开关变了。``(图钉 id, 是否显示)``。"""

    pin_group_changed = Signal(bool)
    """设施名称这一组被整组打开或关掉。"""

    pin_delete_requested = Signal(str)
    """名称树要求删除一枚设施。参数是图钉 id。"""

    line_visible_changed = Signal(str, bool)
    """某一条手绘线的画出开关变了。``(线 id, 是否画出)``。"""

    line_group_changed = Signal(bool)
    """手绘线条这一组被整组打开或关掉。"""

    def __init__(self, parent: QWidget | None = None, *, locate: bool = True) -> None:
        super().__init__(parent)
        self._session: MapSheetSession | None = None
        self._document: MapDocument | None = None
        self._pins: tuple[PinAnnotation, ...] = ()
        self._lines: tuple[LineAnnotation, ...] = ()
        self._locate = locate
        self._syncing = False
        self._check_changed = False
        self._folder_color: Callable[[str], object] | None = None
        self._items_by_id: dict[str, QTreeWidgetItem] = {}
        self._setup_ui()

    def _setup_ui(self) -> None:
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(6)
        hint = QLabel("项目对象、设施和手绘线条。周边线路、河流、地名请在图层表里勾选画出和写名。", self)
        hint.setWordWrap(True)
        hint.setProperty("secondary", True)
        layout.addWidget(hint)
        self._tree = QTreeWidget(self)
        self._tree.setHeaderHidden(True)
        self._tree.setIndentation(16)
        self._tree.setIconSize(QSize(16, 16))
        self._tree.setUniformRowHeights(True)
        self._tree.setExpandsOnDoubleClick(False)
        branch_qss = tree_branch_expander_stylesheet()
        if branch_qss:
            self._tree.setStyleSheet(branch_qss)
        self._tree.currentItemChanged.connect(self._on_current_changed)
        self._tree.itemClicked.connect(self._on_item_clicked)
        self._tree.itemDoubleClicked.connect(self._on_item_double_clicked)
        self._tree.itemChanged.connect(self._on_item_changed)
        self._tree.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
        self._tree.customContextMenuRequested.connect(self._on_context_menu)
        layout.addWidget(self._tree)

    @property
    def tree(self) -> QTreeWidget:
        """内部树控件。测试和页签沿用原来的 ``_tree`` 入口。"""
        return self._tree

    @property
    def items_by_id(self) -> dict[str, QTreeWidgetItem]:
        """项目对象 id → 树节点。"""
        return self._items_by_id

    def bind(self, session: MapSheetSession) -> None:
        """绑到共用会话。会话里的名称显隐变了就刷新勾选。"""
        if self._session is not None:
            self._session.name_visibility_changed.disconnect(self.refresh_checks)
        self._session = session
        session.name_visibility_changed.connect(self.refresh_checks)
        self.rebuild()

    def set_folder_color(self, color_for_folder: Callable[[str], object] | None) -> None:
        """用地图画布的文件夹颜色给对象上色。出图页可以不传。"""
        self._folder_color = color_for_folder

    def set_document(self, document: MapDocument | None) -> None:
        """换一份地图对象。"""
        self._document = document
        self.rebuild()

    def request_delete_pin(self, pin_id: str) -> None:
        """发出删除一枚设施的请求。测试和右键菜单都走这里。"""
        token = (pin_id or "").strip()
        if token:
            self.pin_delete_requested.emit(token)

    def keyPressEvent(self, event) -> None:  # type: ignore[override]
        """名称树里按 Delete 删除当前选中的设施。"""
        if event.key() in {Qt.Key.Key_Delete, Qt.Key.Key_Backspace}:
            item = self._tree.currentItem()
            if item is not None and item.data(0, _ROLE_KIND) == "pin":
                self.request_delete_pin(str(item.data(0, _ROLE_ID) or ""))
                event.accept()
                return
        super().keyPressEvent(event)

    def _on_context_menu(self, pos) -> None:  # noqa: ANN001
        """设施行右键给出删除。项目对象不能从这里删。"""
        item = self._tree.itemAt(pos)
        if item is None or item.data(0, _ROLE_KIND) != "pin":
            return
        pin_id = str(item.data(0, _ROLE_ID) or "")
        if not pin_id:
            return
        menu = QMenu(self)
        menu.addAction("删除设施", lambda: self.request_delete_pin(pin_id))
        menu.exec(self._tree.viewport().mapToGlobal(pos))

    def set_pins(self, pins: Sequence[PinAnnotation] | None) -> None:
        """换一批设施图钉。名称开关仍写回图钉自己的 ``show_label``。"""
        incoming = tuple(pins or ())
        if incoming == self._pins and self._tree.topLevelItemCount():
            self.refresh_checks()
            return
        self._pins = incoming
        self.rebuild()

    def set_lines(self, lines: Sequence[LineAnnotation] | None) -> None:
        """换一批手绘直线、折线和曲线。勾选决定这条线画不画。"""
        incoming = tuple(lines or ())
        if incoming == self._lines and self._tree.topLevelItemCount():
            self.refresh_checks()
            return
        self._lines = incoming
        self.rebuild()

    def rebuild(self) -> None:
        """按当前对象、图钉和会话重画整棵树。"""
        expanded = self._expanded_keys()
        current_id = self._current_feature_id()
        self._syncing = True
        self._tree.clear()
        self._items_by_id.clear()
        try:
            root = self._group_item(self._tree.invisibleRootItem(), "名称", KEY_MASTER, "master")
            project = self._group_item(root, "项目对象", KEY_PROJECT, "group")
            project.setToolTip(0, "只开关项目对象名称，线路和塔位仍留在图上。")
            towers = self._group_item(project, "塔号", KEY_TOWERS, "group")
            towers.setToolTip(0, "只开关塔号名称。塔基名称默认不写在图上，对象本身仍保留。")
            if self._document is not None:
                self._fill_features(project, self._document)
            pins = self._group_item(root, "设施名称", KEY_PINS, "group")
            pins.setToolTip(0, "只开关设施名称，图标仍留在图上。")
            for pin in self._pins:
                item = QTreeWidgetItem(pins, [pin.label or pin.symbol_key])
                item.setData(0, _ROLE_KIND, "pin")
                item.setData(0, _ROLE_ID, pin.id)
                item.setData(0, _ROLE_KEY, pin_key(pin.id))
                item.setFlags(item.flags() | Qt.ItemFlag.ItemIsUserCheckable)
                item.setIcon(0, Icons.map_point())
                item.setToolTip(0, "勾选后画出这一枚设施的名称")
            if self._lines:
                drawn = self._group_item(root, "手绘线条", KEY_DRAWN_LINES, "group")
                drawn.setToolTip(0, "开关用户画的直线、折线和曲线。")
                for index, line in enumerate(self._lines, start=1):
                    title = line.label.strip() or ("曲线" if line.curve else "折线")
                    item = QTreeWidgetItem(drawn, [f"{title} {index}" if not line.label.strip() else title])
                    item.setData(0, _ROLE_KIND, "line")
                    item.setData(0, _ROLE_ID, line.id)
                    item.setData(0, _ROLE_KEY, drawn_line_key(line.id))
                    item.setFlags(item.flags() | Qt.ItemFlag.ItemIsUserCheckable)
                    item.setIcon(0, Icons.map_line())
                    item.setToolTip(0, "勾选后画出这一条手绘线")
            self._apply_checks()
            if expanded:
                self._restore_expanded(expanded)
            else:
                self._tree.expandAll()
        finally:
            self._syncing = False
        if current_id:
            self.select_feature(current_id)

    def refresh_checks(self) -> None:
        """只改勾选，不重建节点。"""
        self._syncing = True
        try:
            self._apply_checks()
        finally:
            self._syncing = False

    def apply_filter(self, text: str) -> None:
        """按名称留下对象。分组在还有可见子项时才显示。"""
        key = text.strip().casefold()
        if key:
            self._tree.expandAll()

        def walk(item: QTreeWidgetItem) -> bool:
            kind = item.data(0, _ROLE_KIND)
            if kind in {"master", "group", "folder", "line-name-group"}:
                visible = any(walk(item.child(index)) for index in range(item.childCount()))
                item.setHidden(bool(key) and not visible)
                return not item.isHidden()
            matched = not key or key in item.text(0).casefold()
            item.setHidden(not matched)
            return matched

        root = self._tree.invisibleRootItem()
        for index in range(root.childCount()):
            walk(root.child(index))

    def select_feature(self, feature_id: str) -> None:
        """在树上选中一个项目对象。"""
        item = self._items_by_id.get(feature_id)
        if item is None:
            self._tree.clearSelection()
            self._tree.setCurrentItem(None)
            return
        self._tree.setCurrentItem(item)
        self._tree.scrollToItem(item)

    def clear_selection(self) -> None:
        """清掉树上的当前项。"""
        self._tree.clearSelection()
        self._tree.setCurrentItem(None)

    def _fill_features(self, project: QTreeWidgetItem, document: MapDocument) -> None:
        folders: dict[str, QTreeWidgetItem] = {}
        for feature in document.features:
            parent = self._folder_item(folders, project, feature.folder)
            item = QTreeWidgetItem(parent, [feature.name])
            item.setData(0, _ROLE_ID, feature.id)
            item.setData(0, _ROLE_KIND, "feature")
            item.setData(0, _ROLE_KEY, project_feature_key(feature.id))
            item.setFlags(item.flags() | Qt.ItemFlag.ItemIsUserCheckable)
            item.setIcon(0, _feature_icon(feature))
            item.setToolTip(0, _feature_tip(feature))
            if self._folder_color is not None:
                color = self._folder_color(feature.folder or feature.id)
                item.setForeground(0, QBrush(color))  # type: ignore[arg-type]
            self._items_by_id[feature.id] = item

    def _folder_item(
        self,
        folders: dict[str, QTreeWidgetItem],
        project: QTreeWidgetItem,
        folder: str,
    ) -> QTreeWidgetItem:
        """按 ``父级 / 子级`` 建出文件夹节点。没有文件夹时挂在项目对象下面。"""
        parent = project
        if not folder:
            return parent
        for path in folder_prefixes(folder):
            found = folders.get(path)
            if found is None:
                part = path.rsplit(" / ", 1)[-1]
                found = QTreeWidgetItem(parent, [part])
                found.setData(0, _ROLE_KIND, "folder")
                found.setData(0, _ROLE_KEY, folder_key(path))
                found.setFlags(found.flags() | Qt.ItemFlag.ItemIsUserCheckable)
                found.setIcon(0, Icons.map_folder())
                if path == folder and self._folder_color is not None:
                    color = self._folder_color(folder)
                    found.setForeground(0, QBrush(color))  # type: ignore[arg-type]
                folders[path] = found
            parent = found
        return parent

    def _group_item(
        self,
        parent: QTreeWidgetItem,
        label: str,
        key: str,
        kind: str,
    ) -> QTreeWidgetItem:
        item = QTreeWidgetItem(parent, [label])
        item.setData(0, _ROLE_KIND, kind)
        item.setData(0, _ROLE_KEY, key)
        item.setFlags(item.flags() | Qt.ItemFlag.ItemIsUserCheckable)
        item.setIcon(0, Icons.map_folder())
        return item

    def _apply_checks(self) -> None:
        visibility = self._visibility()

        def walk(item: QTreeWidgetItem) -> Qt.CheckState:
            kind = item.data(0, _ROLE_KIND)
            if kind == "pin":
                pin_id = str(item.data(0, _ROLE_ID) or "")
                pin = next((entry for entry in self._pins if entry.id == pin_id), None)
                checked = bool(pin and visibility.pin_name_visible(pin.id, show_label=pin.show_label))
                state = Qt.CheckState.Checked if checked else Qt.CheckState.Unchecked
                item.setCheckState(0, state)
                return state
            if kind == "line":
                line_id = str(item.data(0, _ROLE_ID) or "")
                line = next((entry for entry in self._lines if entry.id == line_id), None)
                checked = bool(line and line.visible)
                state = Qt.CheckState.Checked if checked else Qt.CheckState.Unchecked
                item.setCheckState(0, state)
                return state
            if item.childCount() == 0:
                key = str(item.data(0, _ROLE_KEY) or "")
                checked = visibility.visible(*self._ancestor_keys(item), key)
                state = Qt.CheckState.Checked if checked else Qt.CheckState.Unchecked
                item.setCheckState(0, state)
                return state
            child_states = [walk(item.child(index)) for index in range(item.childCount())]
            if child_states and all(state == Qt.CheckState.Checked for state in child_states):
                state = Qt.CheckState.Checked
            elif child_states and all(state == Qt.CheckState.Unchecked for state in child_states):
                state = Qt.CheckState.Unchecked
            else:
                state = Qt.CheckState.PartiallyChecked
            key = str(item.data(0, _ROLE_KEY) or "")
            if key and not visibility.visible(*self._ancestor_keys(item), key):
                if all(entry == Qt.CheckState.Unchecked for entry in child_states):
                    state = Qt.CheckState.Unchecked
                elif state == Qt.CheckState.Checked:
                    state = Qt.CheckState.PartiallyChecked
            item.setCheckState(0, state)
            return state

        root = self._tree.invisibleRootItem()
        for index in range(root.childCount()):
            walk(root.child(index))

    def _on_item_changed(self, item: QTreeWidgetItem, _column: int) -> None:
        if self._syncing or self._session is None:
            return
        self._check_changed = True
        state = item.checkState(0)
        if state == Qt.CheckState.PartiallyChecked:
            return
        checked = state == Qt.CheckState.Checked
        kind = item.data(0, _ROLE_KIND)
        if kind == "pin":
            pin_id = str(item.data(0, _ROLE_ID) or "")
            if pin_id:
                self.pin_label_changed.emit(pin_id, checked)
            return
        if kind == "line":
            line_id = str(item.data(0, _ROLE_ID) or "")
            if line_id:
                self.line_visible_changed.emit(line_id, checked)
            return
        if kind == "group" and item.data(0, _ROLE_KEY) == KEY_DRAWN_LINES:
            self.line_group_changed.emit(checked)
            return
        if kind == "group" and item.data(0, _ROLE_KEY) == KEY_PINS:
            # 先改会话。后面的信号会重填图钉，原来的树节点可能已经被删掉。
            if checked:
                self._reveal_item(item)
            else:
                self._conceal_item(item)
            self.pin_group_changed.emit(checked)
            return
        if checked:
            self._reveal_item(item)
        else:
            self._conceal_item(item)

    def _conceal_item(self, item: QTreeWidgetItem) -> None:
        if self._session is None:
            return
        key = str(item.data(0, _ROLE_KEY) or "")
        if not key:
            return
        visibility = self._visibility().conceal(key)
        # 关掉一组时把子孙也关掉。否则再勾其中一个叶子、祖先被打开后，其余叶子会一起亮起来。
        for child_key in self._descendant_keys(item):
            visibility = visibility.conceal(child_key)
        self._session.set_hidden_name_keys(visibility.keys())

    def _reveal_item(self, item: QTreeWidgetItem) -> None:
        if self._session is None:
            return
        key = str(item.data(0, _ROLE_KEY) or "")
        kind = item.data(0, _ROLE_KIND)
        if kind in {"master", "group", "folder"}:
            keys = [key, *self._ancestor_keys(item), *self._descendant_keys(item)]
        else:
            # 只打开这一片叶子和挡住它的祖先，不把旁边没勾的名字一起打开。
            keys = [key, *self._ancestor_keys(item)]
        visibility = self._visibility().reveal(keys)
        self._session.set_hidden_name_keys(visibility.keys())

    def _ancestor_keys(self, item: QTreeWidgetItem) -> tuple[str, ...]:
        keys: list[str] = []
        parent = item.parent()
        while parent is not None:
            key = parent.data(0, _ROLE_KEY)
            if isinstance(key, str) and key:
                keys.append(key)
            parent = parent.parent()
        return tuple(keys)

    def _descendant_keys(self, item: QTreeWidgetItem) -> tuple[str, ...]:
        keys: list[str] = []
        for index in range(item.childCount()):
            child = item.child(index)
            key = child.data(0, _ROLE_KEY)
            if isinstance(key, str) and key:
                keys.append(key)
            keys.extend(self._descendant_keys(child))
        return tuple(keys)

    def _visibility(self) -> NameVisibility:
        if self._session is None:
            return NameVisibility()
        return self._session.name_visibility()

    def _on_current_changed(self, current: QTreeWidgetItem | None, _previous: QTreeWidgetItem | None) -> None:
        if not self._locate or current is None:
            return
        feature_id = current.data(0, _ROLE_ID)
        if current.data(0, _ROLE_KIND) == "feature" and isinstance(feature_id, str) and feature_id:
            self.feature_activated.emit(feature_id)

    def _on_item_clicked(self, item: QTreeWidgetItem, _column: int) -> None:
        """
        单击文件夹展开或收起。

        点在勾选框上时只改名称，不翻转展开，避免勾一下文件夹就合上。
        """
        if self._check_changed:
            self._check_changed = False
            return
        if item.data(0, _ROLE_KIND) in {"folder", "group", "master"}:
            item.setExpanded(not item.isExpanded())

    def _on_item_double_clicked(self, item: QTreeWidgetItem, _column: int) -> None:
        if not self._locate:
            return
        feature_id = item.data(0, _ROLE_ID)
        if item.data(0, _ROLE_KIND) == "feature" and isinstance(feature_id, str) and feature_id:
            self.feature_focused.emit(feature_id)

    def _current_feature_id(self) -> str:
        item = self._tree.currentItem()
        if item is None or item.data(0, _ROLE_KIND) != "feature":
            return ""
        feature_id = item.data(0, _ROLE_ID)
        return feature_id if isinstance(feature_id, str) else ""

    def _expanded_keys(self) -> set[str]:
        keys: set[str] = set()

        def walk(item: QTreeWidgetItem) -> None:
            key = item.data(0, _ROLE_KEY)
            if item.isExpanded() and isinstance(key, str) and key:
                keys.add(key)
            for index in range(item.childCount()):
                walk(item.child(index))

        root = self._tree.invisibleRootItem()
        for index in range(root.childCount()):
            walk(root.child(index))
        return keys

    def _restore_expanded(self, keys: set[str]) -> None:
        def walk(item: QTreeWidgetItem) -> None:
            key = item.data(0, _ROLE_KEY)
            item.setExpanded(isinstance(key, str) and key in keys)
            for index in range(item.childCount()):
                walk(item.child(index))

        root = self._tree.invisibleRootItem()
        for index in range(root.childCount()):
            walk(root.child(index))


def _feature_icon(feature: MapFeature) -> QIcon:
    """按几何类型选图标：点是塔位、面是范围、其余是线。"""
    kinds = {part.kind for part in feature.parts}
    if kinds == {GeometryKind.POINT}:
        return Icons.map_point()
    if GeometryKind.RING in kinds and GeometryKind.LINE not in kinds:
        return Icons.map_area()
    return Icons.map_line()


def _feature_tip(feature: MapFeature) -> str:
    """对象列表里的提示：点、线或面，以及坐标个数。"""
    kinds = {part.kind for part in feature.parts}
    if kinds == {GeometryKind.POINT}:
        label = "点"
    elif GeometryKind.RING in kinds and GeometryKind.LINE not in kinds:
        label = "面"
    else:
        label = "线"
    kind = "塔号" if is_point_only(feature) else "名称"
    return f"{label} · {feature.point_count} 个坐标。勾选后画出{kind}"
