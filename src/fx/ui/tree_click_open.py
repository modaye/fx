"""左侧树的单击防抖打开：工作表行与普通节点延迟打开，双击补充 Word 文档。

单击后等待一小段时间，期间新的点击或按住修饰键会取消打开，避免多选时误开 Tab；
Word 文档只在单击时选中、双击才交给系统默认程序。
"""

from __future__ import annotations

from typing import Protocol

from PySide6.QtCore import QModelIndex, QTimer, Qt
from PySide6.QtWidgets import QApplication, QTreeView

from fx.ui.tree_model import VfsTreeModel

__all__ = ["TreeClickOpenSink", "TreeClickOpener"]

_OPEN_DEBOUNCE_MS = 280
"""单击后等待时间：期间再次点击或按住修饰键则取消打开，避免多选时误开 Tab。"""


class TreeClickOpenSink(Protocol):
    """防抖打开所需的模型与文档区入口。"""

    def tree_model(self) -> VfsTreeModel | None:
        """当前树模型；未绑定工作区时为 None。"""

    def open_node(self, node_id: str) -> None:
        """按节点打开对应的预览/浏览 Tab。"""

    def open_excel_sheet(self, workbook_id: str, sheet_name: str) -> None:
        """打开工作簿中的某张工作表。"""

    def open_reference_link(self, anchor_id: str, target_id: str) -> None:
        """打开引用目录投影：文件夹留在只读投影里，文件打开原节点。"""

    def is_word_file_node_id(self, node_id: str) -> bool:
        """是否为需要双击才打开的 Word 文档节点。"""


class TreeClickOpener:
    """持有防抖定时器与待打开目标；视图的单击/双击都转发到这里。"""

    def __init__(self, view: QTreeView, sink: TreeClickOpenSink) -> None:
        self._view = view
        self._sink = sink
        self._pending_open_target: tuple[str, ...] | None = None
        self._open_timer = QTimer(view)
        self._open_timer.setSingleShot(True)
        self._open_timer.setInterval(_OPEN_DEBOUNCE_MS)
        self._open_timer.timeout.connect(self._flush)
        view.clicked.connect(self.on_clicked)
        view.doubleClicked.connect(self.on_double_clicked)

    def cancel_pending(self) -> None:
        """丢弃尚未触发的单击打开（例如正在删除行）。"""
        self._open_timer.stop()
        self._pending_open_target = None

    def on_clicked(self, index: QModelIndex) -> None:
        if not index.isValid():
            return
        # 扩展多选（Ctrl/Shift，macOS 上 Command）时不应触发「单击打开」
        mods = QApplication.keyboardModifiers()
        if mods & (
            Qt.KeyboardModifier.ControlModifier
            | Qt.KeyboardModifier.ShiftModifier
            | Qt.KeyboardModifier.MetaModifier
        ):
            self.cancel_pending()
            return
        model = self._sink.tree_model()
        if model is None:
            return
        sheet = model.excel_sheet_from_index(index)
        link = model.reference_link_from_index(index)
        if sheet is not None:
            workbook_id, sheet_name = sheet
            self._pending_open_target = ("sheet", workbook_id, sheet_name)
        elif link is not None:
            anchor_id, target_id = link
            if self._sink.is_word_file_node_id(target_id):
                self.cancel_pending()
                return
            self._pending_open_target = ("ref", anchor_id, target_id)
        else:
            node_id = model.node_id_from_index(index)
            if node_id is None or self._sink.is_word_file_node_id(node_id):
                self.cancel_pending()
                return
            self._pending_open_target = ("node", node_id)
        self._open_timer.start()

    def on_double_clicked(self, index: QModelIndex) -> None:
        """双击打开：Word 文档仅双击时走系统关联程序（单击仅选中）。"""
        model = self._sink.tree_model()
        if not index.isValid() or model is None:
            return
        self.cancel_pending()
        sheet = model.excel_sheet_from_index(index)
        link = model.reference_link_from_index(index)
        if sheet is not None:
            workbook_id, sheet_name = sheet
            self._sink.open_excel_sheet(workbook_id, sheet_name)
            return
        if link is not None:
            anchor_id, target_id = link
            if self._sink.is_word_file_node_id(target_id):
                self._sink.open_node(target_id)
            return
        node_id = model.node_id_from_index(index)
        if node_id is not None and self._sink.is_word_file_node_id(node_id):
            self._sink.open_node(node_id)

    def _flush(self) -> None:
        target = self._pending_open_target
        self._pending_open_target = None
        if target is None or self._sink.tree_model() is None:
            return
        if target[0] == "sheet" and len(target) == 3:
            _, workbook_id, sheet_name = target
            self._sink.open_excel_sheet(workbook_id, sheet_name)
            return
        if target[0] == "ref" and len(target) == 3:
            _, anchor_id, target_id = target
            self._sink.open_reference_link(anchor_id, target_id)
            return
        if target[0] != "node" or len(target) != 2:
            return
        _, node_id = target
        self._sink.open_node(node_id)
