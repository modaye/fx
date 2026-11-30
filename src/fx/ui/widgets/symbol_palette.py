"""符号面板：列出可用符号，支持拖到画布上。

## 为什么用 ``QListWidget`` 而不是自绘

符号项要能被 Qt 的拖放机制识别成 ``mimeData``，自绘控件要自己实现
``mousePressEvent`` / ``mouseMoveEvent`` 一整套拖拽判定，还容易和滚动冲突。
``QListWidget`` + ``setDragEnabled`` 已经把这件事做对了。

## 传输什么

拖拽携带的是**符号 key**（纯文本），不是图片。画布收到 key 后自己去符号库查，
这样拖拽过程不用序列化 ``QPixmap``，也不会因为跨进程拖放把图片搞坏。
格式里带一个私有前缀，避免从别处拖进来一段文字也被当成符号。
"""

from __future__ import annotations

from PySide6.QtCore import QMimeData, QSize, Qt, Signal
from PySide6.QtGui import QDrag, QIcon, QPainter, QPixmap
from PySide6.QtWidgets import (
    QAbstractItemView,
    QHBoxLayout,
    QLabel,
    QListWidget,
    QListWidgetItem,
    QPushButton,
    QVBoxLayout,
    QWidget,
)

from fx.services.map_annotations.model import SymbolDefinition
from fx.services.map_annotations.symbols import SymbolLibrary
from fx.ui.widgets.annotation_painter import icon_geometry

__all__ = ["SYMBOL_MIME_TYPE", "SymbolPalette"]

#: 拖拽携带的 MIME 类型。带 ``x-fx-`` 前缀，避免和别处的纯文本拖放混淆。
SYMBOL_MIME_TYPE = "application/x-fx-map-symbol"

#: 列表项图标边长。
_ITEM_ICON_PX = 28
#: 拖拽时跟随光标的预览图边长。
_DRAG_PREVIEW_PX = 48


def symbol_icon(symbol: SymbolDefinition, size: int) -> QIcon:
    """
    把符号渲染成 ``QIcon``。

    自定义符号直接用图片；内置符号按 :func:`icon_geometry` 画，
    这样面板里的小图标和画布上、导出图里的图标是同一个形状。

    参数:
        symbol: 符号定义。
        size: 图标边长像素。

    返回:
        可用于列表与按钮的图标。
    """
    pixmap = QPixmap(size, size)
    pixmap.fill(Qt.GlobalColor.transparent)
    painter = QPainter(pixmap)
    try:
        painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        if symbol.is_custom and symbol.image_path:
            from PySide6.QtGui import QImage

            image = QImage(symbol.image_path)
            if not image.isNull():
                scaled = image.scaled(
                    size,
                    size,
                    Qt.AspectRatioMode.KeepAspectRatio,
                    Qt.TransformationMode.SmoothTransformation,
                )
                painter.drawImage(
                    (size - scaled.width()) / 2,
                    (size - scaled.height()) / 2,
                    scaled,
                )
                return QIcon(pixmap)
        from PySide6.QtCore import QRectF
        from PySide6.QtGui import QColor, QPen

        rect = QRectF(1, 1, size - 2, size - 2)
        color = QColor(symbol.color)
        for path, fill, outlined in icon_geometry(symbol.icon, rect, color):
            painter.setPen(QPen(fill.darker(150), max(size * 0.045, 0.8)) if outlined else Qt.PenStyle.NoPen)
            painter.setBrush(fill)
            painter.drawPath(path)
    finally:
        painter.end()
    return QIcon(pixmap)


class _SymbolList(QListWidget):
    """支持拖出的符号列表。"""

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setDragEnabled(True)
        self.setDragDropMode(QAbstractItemView.DragDropMode.DragOnly)
        self.setSelectionMode(QAbstractItemView.SelectionMode.SingleSelection)
        self.setIconSize(QSize(_ITEM_ICON_PX, _ITEM_ICON_PX))
        self.setSpacing(2)

    def startDrag(self, supported_actions: Qt.DropAction) -> None:
        """把选中符号的 key 放进 ``QMimeData``，并拖一张预览图。"""
        item = self.currentItem()
        if item is None:
            return
        key = item.data(Qt.ItemDataRole.UserRole)
        if not isinstance(key, str) or not key:
            return

        mime = QMimeData()
        mime.setData(SYMBOL_MIME_TYPE, key.encode("utf-8"))
        mime.setText(key)

        drag = QDrag(self)
        drag.setMimeData(mime)
        preview = item.icon().pixmap(_DRAG_PREVIEW_PX, _DRAG_PREVIEW_PX)
        if not preview.isNull():
            drag.setPixmap(preview)
            # 让光标压在预览图中心，落点更符合直觉。
            drag.setHotSpot(preview.rect().center())
        drag.exec(Qt.DropAction.CopyAction)


class SymbolPalette(QWidget):
    """左侧符号面板：内置符号 + 自定义符号，可拖到画布上。"""

    add_requested = Signal(str)
    """用户双击符号或点「放到中心」时发出，携带符号 key。"""

    add_custom_requested = Signal()
    """用户点「上传图标」时发出。文件选择由页签负责，面板不直接弹文件框。"""

    delete_custom_requested = Signal(str)
    """用户要删除某个自定义符号时发出，携带 key。"""

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._library: SymbolLibrary | None = None
        self._setup_ui()

    def _setup_ui(self) -> None:
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(6)

        hint = QLabel("符号（拖到画布，或双击放到中心）", self)
        hint.setWordWrap(True)
        hint.setProperty("secondary", True)
        layout.addWidget(hint)

        self._list = _SymbolList(self)
        self._list.itemDoubleClicked.connect(self._on_double_clicked)
        layout.addWidget(self._list, 1)

        legend_hint = QLabel("图例只列画布上实际出现的符号。", self)
        legend_hint.setWordWrap(True)
        legend_hint.setProperty("secondary", True)
        layout.addWidget(legend_hint)

        buttons = QHBoxLayout()
        buttons.setSpacing(6)
        self._add_button = QPushButton("上传图标", self)
        self._add_button.clicked.connect(self.add_custom_requested.emit)
        self._delete_button = QPushButton("删除所选自定义", self)
        self._delete_button.clicked.connect(self._on_delete_clicked)
        buttons.addWidget(self._add_button)
        buttons.addWidget(self._delete_button)
        layout.addLayout(buttons)
        self._refresh_buttons()

    def set_library(self, library: SymbolLibrary) -> None:
        """绑定符号库并刷新列表。自定义符号变化后要再调一次 :meth:`refresh`。"""
        self._library = library
        self.refresh()

    def refresh(self) -> None:
        """重建列表。内置与自定义分组显示，自定义项才允许删除。"""
        current_key = self.selected_key()
        self._list.clear()
        if self._library is None:
            return
        builtins = [symbol for symbol in self._library.all_symbols() if not symbol.is_custom]
        customs = list(self._library.custom_symbols())
        for symbol in builtins:
            self._append_item(symbol, deletable=False)
        for symbol in customs:
            self._append_item(symbol, deletable=True)

        if current_key:
            self.select_key(current_key)
        self._refresh_buttons()

    def _append_item(self, symbol: SymbolDefinition, *, deletable: bool) -> None:
        """加一行。自定义项在名称后加个标记，便于一眼区分。"""
        text = symbol.label if not deletable else f"{symbol.label}（自定义）"
        item = QListWidgetItem(symbol_icon(symbol, _ITEM_ICON_PX), text)
        item.setData(Qt.ItemDataRole.UserRole, symbol.key)
        item.setData(Qt.ItemDataRole.UserRole + 1, deletable)
        item.setToolTip("拖到画布上放置" if not deletable else "拖到画布上放置；可从下方按钮删除")
        self._list.addItem(item)

    def selected_key(self) -> str:
        """当前选中的符号 key。没选中时是空串。"""
        item = self._list.currentItem()
        if item is None:
            return ""
        key = item.data(Qt.ItemDataRole.UserRole)
        return key if isinstance(key, str) else ""

    def select_key(self, key: str) -> None:
        """按 key 选中。用于刷新后保持选中项。"""
        for index in range(self._list.count()):
            item = self._list.item(index)
            if item is not None and item.data(Qt.ItemDataRole.UserRole) == key:
                self._list.setCurrentItem(item)
                return

    def _on_double_clicked(self, item: QListWidgetItem) -> None:
        key = item.data(Qt.ItemDataRole.UserRole)
        if isinstance(key, str) and key:
            self.add_requested.emit(key)

    def _on_delete_clicked(self) -> None:
        item = self._list.currentItem()
        if item is None:
            return
        if not item.data(Qt.ItemDataRole.UserRole + 1):
            return
        key = item.data(Qt.ItemDataRole.UserRole)
        if isinstance(key, str) and key:
            self.delete_custom_requested.emit(key)

    def _refresh_buttons(self) -> None:
        """删除按钮只对自定义符号可用。内置符号删不掉，按钮该灰着。"""
        item = self._list.currentItem()
        can_delete = bool(item is not None and item.data(Qt.ItemDataRole.UserRole + 1))
        self._delete_button.setEnabled(can_delete)
