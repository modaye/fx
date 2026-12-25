"""地图页与出图页共用的图层表。

同一行同时管「画出」和「写名」：线路、河流、地名不再拆到左右两棵树上。
设施格仍可拖到图上落点。拖拽仍携带符号 key，画布和出图页用同一套 MIME。
"""

from __future__ import annotations

from PySide6.QtCore import QMimeData, QSize, Qt, Signal
from PySide6.QtGui import QDrag, QIcon
from PySide6.QtWidgets import (
    QAbstractItemView,
    QCheckBox,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QMenu,
    QPushButton,
    QTreeWidget,
    QTreeWidgetItem,
    QVBoxLayout,
    QWidget,
)

from fx.features.map.application.api import SymbolDefinition
from fx.features.map.presentation.drawing import SymbolLibrary
from fx.features.map.presentation.drawing import (
    LEGEND_CELLS,
    LegendCell,
    canonical_marker_kind,
    cell_identity,
    place_visibility_choices,
)
from fx.features.map.presentation.sheet_session import MapSheetSession
from fx.features.map.presentation.widgets.legend_edit_dialogs import AddLegendCellDialog
from fx.features.map.presentation.widgets.symbol_palette import SYMBOL_MIME_TYPE, symbol_icon

__all__ = ["LegendPanel"]

_ITEM_ICON_PX = 22
_DRAG_PREVIEW_PX = 48
_COL_LABEL = 0
_COL_DRAW = 1
_COL_NAME = 2
_ROLE_IDENTITY = Qt.ItemDataRole.UserRole
_ROLE_KIND = Qt.ItemDataRole.UserRole + 1
_ROLE_CELL_ROLE = Qt.ItemDataRole.UserRole + 2
_ROLE_STYLE_KEY = Qt.ItemDataRole.UserRole + 3
_ROLE_PLACE_KEY = Qt.ItemDataRole.UserRole + 4


class _LegendList(QTreeWidget):
    """三列图层表：图层名、画出、写名。测试仍走 ``count`` / ``item``。"""

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setColumnCount(3)
        self.setHeaderLabels(["图层", "画出", "写名"])
        self.setRootIsDecorated(False)
        self.setIndentation(0)
        self.setUniformRowHeights(True)
        self.setDragEnabled(True)
        self.setDragDropMode(QAbstractItemView.DragDropMode.DragOnly)
        self.setSelectionMode(QAbstractItemView.SelectionMode.SingleSelection)
        self.setIconSize(QSize(_ITEM_ICON_PX, _ITEM_ICON_PX))
        header = self.header()
        header.setStretchLastSection(False)
        header.setSectionResizeMode(_COL_LABEL, QHeaderView.ResizeMode.Stretch)
        header.setSectionResizeMode(_COL_DRAW, QHeaderView.ResizeMode.ResizeToContents)
        header.setSectionResizeMode(_COL_NAME, QHeaderView.ResizeMode.ResizeToContents)
        header.setDefaultAlignment(Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter)

    def count(self) -> int:
        """顶层行数。兼容原来的列表接口。"""
        return self.topLevelItemCount()

    def item(self, index: int) -> QTreeWidgetItem | None:
        """第 ``index`` 行。兼容原来的列表接口。"""
        return self.topLevelItem(index)

    def startDrag(self, supported_actions: Qt.DropAction) -> None:
        item = self.currentItem()
        if item is None or item.data(_COL_LABEL, _ROLE_CELL_ROLE) != "marker":
            return
        key = item.data(_COL_LABEL, _ROLE_KIND)
        if not isinstance(key, str) or not key:
            return
        mime = QMimeData()
        mime.setData(SYMBOL_MIME_TYPE, key.encode("utf-8"))
        mime.setText(key)
        drag = QDrag(self)
        drag.setMimeData(mime)
        preview = item.icon(_COL_LABEL).pixmap(_DRAG_PREVIEW_PX, _DRAG_PREVIEW_PX)
        if not preview.isNull():
            drag.setPixmap(preview)
            drag.setHotSpot(preview.rect().center())
        drag.exec(Qt.DropAction.CopyAction)


class LegendPanel(QWidget):
    """图层表：设施可拖可落点，线路和地名在同一行勾选画出与写名。"""

    add_requested = Signal(str)
    """双击设施格，请地图页放到视口中心。"""

    symbol_chosen = Signal(str)
    """单击设施格。地图页用来切换落点符号，或改已选中图钉。"""

    add_custom_requested = Signal()
    """上传自定义图标。"""

    delete_custom_requested = Signal(str)
    """删除某个自定义符号。"""

    edit_symbol_requested = Signal(str)
    """双击非线条格，改名称和图标。"""

    edit_line_requested = Signal(str)
    """双击线条格，改颜色和线宽。"""

    reset_symbol_requested = Signal(str)
    """恢复这一格的默认名称和图标。"""

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._session: MapSheetSession | None = None
        self._library: SymbolLibrary | None = None
        self._editable = True
        self._syncing = False
        self._setup_ui()

    def _setup_ui(self) -> None:
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(6)

        hint = QLabel("同一行管画出和写名。对象没画出来时，写名会灰掉。设施可拖到图上。", self)
        hint.setWordWrap(True)
        hint.setProperty("secondary", True)
        layout.addWidget(hint)

        self._list = _LegendList(self)
        self._list.itemClicked.connect(self._on_clicked)
        self._list.itemDoubleClicked.connect(self._on_double_clicked)
        self._list.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
        self._list.customContextMenuRequested.connect(self._on_context_menu)
        layout.addWidget(self._list, 1)

        buttons = QHBoxLayout()
        buttons.setSpacing(6)
        self._add_button = QPushButton("上传图标", self)
        self._add_button.clicked.connect(self.add_custom_requested.emit)
        self._delete_button = QPushButton("删除所选自定义", self)
        self._delete_button.clicked.connect(self._on_delete_clicked)
        buttons.addWidget(self._add_button)
        buttons.addWidget(self._delete_button)
        layout.addLayout(buttons)

    def bind(self, session: MapSheetSession, library: SymbolLibrary) -> None:
        """绑到共用会话和符号库。会话变化时刷新表格。"""
        if self._session is not None:
            self._session.legend_changed.disconnect(self.refresh)
            self._session.visibility_changed.disconnect(self.sync_checks)
            self._session.name_visibility_changed.disconnect(self.sync_checks)
        self._session = session
        self._library = library
        session.legend_changed.connect(self.refresh)
        session.visibility_changed.connect(self.sync_checks)
        session.name_visibility_changed.connect(self.sync_checks)
        self.refresh()

    def set_editable(self, enabled: bool) -> None:
        """场景未命中时仍显示图层表，但不允许改和落点。"""
        self._editable = enabled
        self.setEnabled(True)
        self._add_button.setEnabled(enabled)
        self._refresh_buttons()
        self._list.setDragEnabled(enabled)
        self.refresh()

    def refresh(self) -> None:
        """按会话重建表格，尽量保住当前选中项和滚动位置。"""
        if self._session is None:
            return
        current = self.selected_key()
        scroll = self._list.verticalScrollBar().value()
        self._syncing = True
        self._list.clear()
        try:
            shown_markers = {
                canonical_marker_kind(cell.kind)
                for cell in self._session.legend_cells
                if cell.role == "marker"
            }
            if not self._session.north_visible():
                north = next((cell for cell in LEGEND_CELLS if cell.role == "north"), None)
                if north is not None:
                    self._append_cell(north)
            for cell in self._session.legend_cells:
                self._append_cell(cell)
            if self._library is not None:
                for symbol in self._library.custom_symbols():
                    if symbol.key not in shown_markers:
                        self._append_custom(symbol)
            self._append_place_rows()
            self._append_railway()
        finally:
            self._syncing = False
        if current:
            self.select_key(current)
        self._list.verticalScrollBar().setValue(scroll)
        self._refresh_buttons()

    def sync_checks(self) -> None:
        """只改勾选状态，不重建表格。避免一勾选列表就跳回顶部。"""
        if self._session is None:
            return
        self._syncing = True
        try:
            for index in range(self._list.count()):
                item = self._list.item(index)
                if item is None:
                    continue
                self._sync_row_checks(item)
        finally:
            self._syncing = False
        self._refresh_buttons()

    def _sync_row_checks(self, item: QTreeWidgetItem) -> None:
        """按会话刷新这一行的画出、写名。"""
        if self._session is None:
            return
        role = item.data(_COL_LABEL, _ROLE_CELL_ROLE)
        drawn = True
        named: bool | None = None
        if role == "north":
            drawn = self._session.north_visible()
        elif role == "line":
            style_key = item.data(_COL_LABEL, _ROLE_STYLE_KEY)
            drawn = isinstance(style_key, str) and style_key in self._session.visible_line_keys
            named = (
                self._session.name_visibility().line_name_visible(style_key)
                if isinstance(style_key, str)
                else True
            )
        elif role == "place-level":
            place_key = item.data(_COL_LABEL, _ROLE_PLACE_KEY)
            drawn = isinstance(place_key, str) and place_key in self._session.visible_place_keys
            named = (
                self._session.name_visibility().place_name_visible(place_key)
                if isinstance(place_key, str)
                else True
            )
        else:
            return
        draw = self.draw_box(item)
        if draw is not None:
            draw.blockSignals(True)
            draw.setChecked(drawn)
            draw.setEnabled(self._editable)
            draw.blockSignals(False)
        name = self.name_box(item)
        if name is not None and named is not None:
            name.blockSignals(True)
            name.setChecked(named)
            enabled = self._editable and drawn
            name.setEnabled(enabled)
            name.setToolTip(
                "勾选后写出这类名字" if drawn else "先打开「画出」，才能写这类名字"
            )
            name.blockSignals(False)

    def selected_key(self) -> str:
        """当前选中的设施符号 key。没选中时是空串。"""
        item = self._list.currentItem()
        if item is None or item.data(_COL_LABEL, _ROLE_CELL_ROLE) != "marker":
            return ""
        key = item.data(_COL_LABEL, _ROLE_KIND)
        return key if isinstance(key, str) else ""

    def select_key(self, key: str) -> None:
        """按符号 key 选中设施格。"""
        wanted = canonical_marker_kind(key)
        for index in range(self._list.count()):
            item = self._list.item(index)
            if (
                item is not None
                and item.data(_COL_LABEL, _ROLE_KIND) == wanted
                and item.data(_COL_LABEL, _ROLE_CELL_ROLE) == "marker"
            ):
                self._list.setCurrentItem(item)
                return

    def draw_box(self, item: QTreeWidgetItem) -> QCheckBox | None:
        """这一行的「画出」勾选框。没有时返回 ``None``。"""
        return self._box_at(item, _COL_DRAW)

    def name_box(self, item: QTreeWidgetItem) -> QCheckBox | None:
        """这一行的「写名」勾选框。没有时返回 ``None``。"""
        return self._box_at(item, _COL_NAME)

    def _box_at(self, item: QTreeWidgetItem, column: int) -> QCheckBox | None:
        widget = self._list.itemWidget(item, column)
        if widget is None:
            return None
        box = widget.findChild(QCheckBox)
        return box if isinstance(box, QCheckBox) else None

    def _append_cell(self, cell: LegendCell) -> None:
        label = self._session.display_label(cell) if self._session is not None else cell.label
        item = QTreeWidgetItem([label, "", ""])
        item.setIcon(_COL_LABEL, self._icon_for(cell))
        item.setData(_COL_LABEL, _ROLE_IDENTITY, cell_identity(cell))
        item.setData(
            _COL_LABEL,
            _ROLE_KIND,
            canonical_marker_kind(cell.kind) if cell.role == "marker" else cell.kind,
        )
        item.setData(_COL_LABEL, _ROLE_CELL_ROLE, cell.role)
        item.setData(_COL_LABEL, _ROLE_STYLE_KEY, cell.style_key)
        item.setFlags(item.flags() | Qt.ItemFlag.ItemIsEnabled | Qt.ItemFlag.ItemIsSelectable)
        self._list.addTopLevelItem(item)
        if cell.role == "marker":
            item.setToolTip(_COL_LABEL, "拖到图上放置；单击选用，双击放到视口中心")
            return
        if cell.role == "line":
            drawn = self._cell_checked(cell)
            named = self._line_name_checked(cell.style_key)
            self._put_draw_box(item, drawn, "勾选后地图和成品都画这类线。双击改颜色和线宽")
            self._put_name_box(item, named, drawn, "勾选后写出这类线路的名称")
            item.setToolTip(_COL_LABEL, "画出控制线条；写名控制名称。双击改颜色和线宽")
            return
        if cell.role == "north":
            self._put_draw_box(item, self._cell_checked(cell), "勾选后成品画出指北针")
            item.setToolTip(_COL_LABEL, "勾选后成品画出指北针")
            return
        item.setToolTip(_COL_LABEL, "这一格只改地名符号和图标。符号画出和写名在下方地名级别里勾选")

    def _append_custom(self, symbol: SymbolDefinition) -> None:
        item = QTreeWidgetItem([f"{symbol.label}（自定义）", "", ""])
        item.setIcon(_COL_LABEL, symbol_icon(symbol, _ITEM_ICON_PX))
        item.setData(_COL_LABEL, _ROLE_IDENTITY, f"marker:{symbol.key}")
        item.setData(_COL_LABEL, _ROLE_KIND, symbol.key)
        item.setData(_COL_LABEL, _ROLE_CELL_ROLE, "marker")
        item.setData(_COL_LABEL, _ROLE_STYLE_KEY, "")
        item.setToolTip(_COL_LABEL, "拖到画布上放置；可从下方按钮删除")
        self._list.addTopLevelItem(item)

    def _append_place_rows(self) -> None:
        if self._session is None:
            return
        visible = set(self._session.visible_place_keys)
        for key, label in place_visibility_choices():
            item = QTreeWidgetItem([label, "", ""])
            item.setData(_COL_LABEL, _ROLE_IDENTITY, f"place-level:{key}")
            item.setData(_COL_LABEL, _ROLE_KIND, key)
            item.setData(_COL_LABEL, _ROLE_CELL_ROLE, "place-level")
            item.setData(_COL_LABEL, _ROLE_PLACE_KEY, key)
            item.setFlags(item.flags() | Qt.ItemFlag.ItemIsEnabled | Qt.ItemFlag.ItemIsSelectable)
            drawn = key in visible
            named = self._session.name_visibility().place_name_visible(key)
            self._list.addTopLevelItem(item)
            self._put_draw_box(item, drawn, "勾选后成品画出这一级地名符号")
            self._put_name_box(item, named, drawn, "勾选后写出这一级地名")
            item.setToolTip(_COL_LABEL, "画出控制地名符号；写名控制名字")

    def _append_railway(self) -> None:
        if self._session is None:
            return
        if any(cell.style_key == "railway" for cell in self._session.legend_cells):
            return
        item = QTreeWidgetItem(["铁路", "", ""])
        item.setData(_COL_LABEL, _ROLE_IDENTITY, "line:railway")
        item.setData(_COL_LABEL, _ROLE_KIND, "railway")
        item.setData(_COL_LABEL, _ROLE_CELL_ROLE, "line")
        item.setData(_COL_LABEL, _ROLE_STYLE_KEY, "railway")
        item.setFlags(item.flags() | Qt.ItemFlag.ItemIsEnabled | Qt.ItemFlag.ItemIsSelectable)
        drawn = "railway" in self._session.visible_line_keys
        named = self._session.name_visibility().line_name_visible("railway")
        self._list.addTopLevelItem(item)
        self._put_draw_box(item, drawn, "勾选后成品画出铁路")
        self._put_name_box(item, named, drawn, "勾选后写出铁路名称")
        item.setToolTip(_COL_LABEL, "画出控制铁路；写名控制名称")

    def _put_draw_box(self, item: QTreeWidgetItem, checked: bool, tooltip: str) -> None:
        box = self._make_box(checked, self._editable, tooltip)
        box.toggled.connect(lambda on, row=item: self._on_draw_toggled(row, on))
        self._list.setItemWidget(item, _COL_DRAW, self._center(box))

    def _put_name_box(self, item: QTreeWidgetItem, checked: bool, drawn: bool, tooltip: str) -> None:
        enabled = self._editable and drawn
        hint = tooltip if drawn else "先打开「画出」，才能写这类名字"
        box = self._make_box(checked, enabled, hint)
        box.toggled.connect(lambda on, row=item: self._on_name_toggled(row, on))
        self._list.setItemWidget(item, _COL_NAME, self._center(box))

    def _make_box(self, checked: bool, enabled: bool, tooltip: str) -> QCheckBox:
        box = QCheckBox()
        box.setChecked(checked)
        box.setEnabled(enabled)
        box.setToolTip(tooltip)
        box.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        return box

    def _center(self, box: QCheckBox) -> QWidget:
        wrap = QWidget(self._list)
        layout = QHBoxLayout(wrap)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.addStretch(1)
        layout.addWidget(box)
        layout.addStretch(1)
        return wrap

    def _cell_checked(self, cell: LegendCell) -> bool:
        if self._session is None:
            return True
        if cell.role == "north":
            return self._session.north_visible()
        if cell.role == "line" and cell.style_key:
            return cell.style_key in self._session.visible_line_keys
        return True

    def _line_name_checked(self, style_key: str) -> bool:
        if self._session is None or not style_key:
            return True
        return self._session.name_visibility().line_name_visible(style_key)

    def _icon_for(self, cell: LegendCell) -> QIcon:
        kind = canonical_marker_kind(cell.kind) if cell.role == "marker" else cell.kind
        image_path = ""
        if self._session is not None:
            image_path = self._session.icons.get(kind, "")
        if not image_path and self._library is not None and cell.role == "marker":
            image_path = self._library.fallback(kind).image_path or ""
        if image_path:
            symbol = SymbolDefinition(
                key=kind,
                label=cell.label,
                color=cell.color,
                icon="custom",
                image_path=image_path,
            )
            return symbol_icon(symbol, _ITEM_ICON_PX)
        if self._library is not None and cell.role == "marker":
            return symbol_icon(self._library.fallback(kind), _ITEM_ICON_PX)
        symbol = SymbolDefinition(key=cell.kind, label=cell.label, color=cell.color, icon=cell.kind)
        return symbol_icon(symbol, _ITEM_ICON_PX)

    def _on_clicked(self, item: QTreeWidgetItem | None, _column: int) -> None:
        if item is None or not self._editable or item.data(_COL_LABEL, _ROLE_CELL_ROLE) != "marker":
            return
        key = item.data(_COL_LABEL, _ROLE_KIND)
        if isinstance(key, str) and key:
            self.symbol_chosen.emit(key)

    def _on_double_clicked(self, item: QTreeWidgetItem | None, _column: int) -> None:
        if item is None:
            return
        role = item.data(_COL_LABEL, _ROLE_CELL_ROLE)
        if role == "marker" and self._editable:
            key = item.data(_COL_LABEL, _ROLE_KIND)
            if isinstance(key, str) and key:
                self.add_requested.emit(key)
            return
        if not self._editable:
            return
        if role == "line":
            style_key = item.data(_COL_LABEL, _ROLE_STYLE_KEY)
            if isinstance(style_key, str) and style_key:
                self.edit_line_requested.emit(style_key)
            return
        if role in {"place", "north"}:
            kind = item.data(_COL_LABEL, _ROLE_KIND)
            if isinstance(kind, str) and kind:
                self.edit_symbol_requested.emit(kind)

    def _on_draw_toggled(self, item: QTreeWidgetItem, checked: bool) -> None:
        if self._syncing or self._session is None or not self._editable:
            return
        role = item.data(_COL_LABEL, _ROLE_CELL_ROLE)
        if role == "north":
            self._session.set_north_visible(checked)
            return
        if role == "line":
            style_key = item.data(_COL_LABEL, _ROLE_STYLE_KEY)
            if isinstance(style_key, str) and style_key:
                self._session.toggle_line(style_key, checked)
            return
        if role == "place-level":
            place_key = item.data(_COL_LABEL, _ROLE_PLACE_KEY)
            if isinstance(place_key, str) and place_key:
                self._session.toggle_place(place_key, checked)

    def _on_name_toggled(self, item: QTreeWidgetItem, checked: bool) -> None:
        if self._syncing or self._session is None or not self._editable:
            return
        role = item.data(_COL_LABEL, _ROLE_CELL_ROLE)
        if role == "line":
            style_key = item.data(_COL_LABEL, _ROLE_STYLE_KEY)
            if isinstance(style_key, str) and style_key:
                self._session.set_line_name_visible(style_key, checked)
            return
        if role == "place-level":
            place_key = item.data(_COL_LABEL, _ROLE_PLACE_KEY)
            if isinstance(place_key, str) and place_key:
                self._session.set_place_name_visible(place_key, checked)

    def _on_context_menu(self, pos) -> None:
        """右键菜单：增删格子、改线条和符号，并可恢复整张表。"""
        if self._session is None or not self._editable:
            return
        item = self._list.itemAt(pos)
        menu = QMenu(self)
        self._fill_legend_menu(menu, item)
        if menu.isEmpty():
            return
        self._popup_menu(menu, self._list.viewport().mapToGlobal(pos))

    def _popup_menu(self, menu: QMenu, global_pos) -> None:  # noqa: ANN001
        """弹出右键菜单。测试可替换这一处，避免卡住事件循环。"""
        menu.exec(global_pos)

    def _fill_legend_menu(self, menu: QMenu, item: QTreeWidgetItem | None) -> None:
        """地图页和出图页共用的完整图例菜单。"""
        menu.addAction("添加图例项…", self._add_cell)
        if item is not None:
            identity = item.data(_COL_LABEL, _ROLE_IDENTITY)
            role = item.data(_COL_LABEL, _ROLE_CELL_ROLE)
            if role == "line":
                style_key = item.data(_COL_LABEL, _ROLE_STYLE_KEY)
                if isinstance(style_key, str) and style_key:
                    menu.addAction("编辑线条样式…", lambda key=style_key: self.edit_line_requested.emit(key))
            elif role in {"marker", "place", "north"}:
                kind = item.data(_COL_LABEL, _ROLE_KIND)
                if isinstance(kind, str) and kind:
                    menu.addAction("编辑名称和图标…", lambda value=kind: self.edit_symbol_requested.emit(value))
                    reset = menu.addAction(
                        "恢复默认名称和图标",
                        lambda value=kind: self.reset_symbol_requested.emit(value),
                    )
                    reset.setEnabled(self._symbol_customized(kind))
            if isinstance(identity, str) and not identity.startswith("place-level:") and identity != "line:railway":
                menu.addAction("删除此项", lambda value=identity: self._remove_identity(value))
        menu.addSeparator()
        menu.addAction("上传图标…", self.add_custom_requested.emit)
        menu.addAction("恢复内置图例表", lambda: self._session.replace_cells(LEGEND_CELLS) if self._session else None)

    def _symbol_customized(self, kind: str) -> bool:
        """这一格是否改过名称或图标。"""
        if self._session is None:
            return False
        if kind in self._session.labels or kind in self._session.icons:
            return True
        if self._library is None:
            return False
        symbol = self._library.fallback(kind)
        return bool(symbol.image_path)

    def _add_cell(self) -> None:
        """添加图例格。和图幅上的施工图例用同一只对话框。"""
        if self._session is None:
            return
        from PySide6.QtWidgets import QDialog

        dialog = AddLegendCellDialog(self, list(self._session.legend_cells))
        if dialog.exec() != QDialog.DialogCode.Accepted:
            return
        cell = dialog.cell()
        if cell is None:
            return
        cells = list(self._session.legend_cells)
        cells.append(cell)
        self._session.replace_cells(cells)

    def _remove_identity(self, identity: str) -> None:
        if self._session is None:
            return
        cells = [cell for cell in self._session.legend_cells if cell_identity(cell) != identity]
        self._session.replace_cells(cells)

    def _on_delete_clicked(self) -> None:
        item = self._list.currentItem()
        if item is None or item.data(_COL_LABEL, _ROLE_CELL_ROLE) != "marker":
            return
        key = item.data(_COL_LABEL, _ROLE_KIND)
        if not isinstance(key, str) or not key or self._library is None:
            return
        custom_keys = {symbol.key for symbol in self._library.custom_symbols()}
        if key in custom_keys:
            self.delete_custom_requested.emit(key)

    def _refresh_buttons(self) -> None:
        item = self._list.currentItem()
        can_delete = False
        if self._editable and item is not None and self._library is not None:
            key = item.data(_COL_LABEL, _ROLE_KIND)
            custom_keys = {symbol.key for symbol in self._library.custom_symbols()}
            can_delete = isinstance(key, str) and key in custom_keys
        self._delete_button.setEnabled(can_delete)
        self._add_button.setEnabled(self._editable)
