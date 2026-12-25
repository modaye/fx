"""预览图面的撤销与重做。

用 Qt 自带的 :class:`QUndoStack`。拖动物体时只在鼠标松开时记一笔，
不会每个像素都进栈，既省内存也符合「拖完再撤销」的习惯。
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Callable

from PySide6.QtCore import QPointF
from PySide6.QtGui import QUndoCommand, QUndoStack

if TYPE_CHECKING:
    from fx.features.map.presentation.drawing import (
        LegendCell,
        LineStyle,
        TextStyle,
    )
    from fx.features.map.presentation.widgets.sheet_preview_canvas import ExportPreviewCanvas

__all__ = [
    "AddLegendCellCommand",
    "AddMarkerCommand",
    "AddTextCommand",
    "EditTextCommand",
    "LegendCellsCommand",
    "LegendSymbolCommand",
    "LineStyleCommand",
    "MoveItemsCommand",
    "RemoveItemsCommand",
    "SheetPreviewUndo",
]


class SheetPreviewUndo:
    """画布上的撤销栈。换底图时清空。"""

    def __init__(self, canvas: ExportPreviewCanvas) -> None:
        self._canvas = canvas
        self.stack = QUndoStack(canvas)
        self.stack.setUndoLimit(80)

    def clear(self) -> None:
        """底图或事实重建后，旧命令里的对象已经失效。"""
        self.stack.clear()

    def push(self, command: QUndoCommand) -> None:
        """压入一条命令。``redo`` 会立刻执行。"""
        self.stack.push(command)


class MoveItemsCommand(QUndoCommand):
    """一次拖动的起止位置。按下时记起点，松开时才入栈。"""

    def __init__(
        self,
        moves: list[tuple[object, QPointF, bool, QPointF]],
        on_changed: Callable[[], None] | None = None,
    ) -> None:
        """
        ``moves`` 每一项是 ``(对象, 旧位置, 拖前是否已用户移动, 新位置)``。
        撤销时按「拖前」状态恢复；重做后一律算用户拖过。
        """
        super().__init__("移动")
        self._moves = [(item, QPointF(old), was_user, QPointF(new)) for item, old, was_user, new in moves]
        self._on_changed = on_changed

    def undo(self) -> None:
        for item, old, was_user, _new in self._moves:
            _set_pos(item, old, as_user=was_user)
        if self._on_changed is not None:
            self._on_changed()

    def redo(self) -> None:
        for item, _old, _was_user, new in self._moves:
            _set_pos(item, new, as_user=True)
        if self._on_changed is not None:
            self._on_changed()


class AddMarkerCommand(QUndoCommand):
    """从图例拖上或程序放下一个设施。"""

    def __init__(self, canvas: ExportPreviewCanvas, kind: str, pos: QPointF) -> None:
        super().__init__("添加设施")
        self._canvas = canvas
        self._kind = kind
        self._pos = QPointF(pos)
        self._item = None

    def undo(self) -> None:
        if self._item is not None:
            self._canvas.discard_user_item(self._item)
            self._item = None

    def redo(self) -> None:
        self._item = self._canvas.place_marker(self._kind, self._pos, record_undo=False)


class AddTextCommand(QUndoCommand):
    """添加一段自由文字。"""

    def __init__(
        self,
        canvas: ExportPreviewCanvas,
        text: str,
        pos: QPointF,
        style: TextStyle,
    ) -> None:
        super().__init__("添加文字")
        self._canvas = canvas
        self._text = text
        self._pos = QPointF(pos)
        self._style = style
        self._item = None

    def undo(self) -> None:
        if self._item is not None:
            self._canvas.discard_user_item(self._item)
            self._item = None

    def redo(self) -> None:
        self._item = self._canvas.add_text_at(self._text, self._pos, self._style, record_undo=False)


class EditTextCommand(QUndoCommand):
    """改已有文字的内容和样式。"""

    def __init__(
        self,
        canvas: ExportPreviewCanvas,
        item: object,
        old_text: str,
        old_style: TextStyle,
        new_text: str,
        new_style: TextStyle,
    ) -> None:
        super().__init__("编辑文字")
        self._canvas = canvas
        self._item = item
        self._old_text = old_text
        self._old_style = old_style
        self._new_text = new_text
        self._new_style = new_style

    def undo(self) -> None:
        self._canvas.apply_text_item(self._item, self._old_text, self._old_style, record_undo=False)

    def redo(self) -> None:
        self._canvas.apply_text_item(self._item, self._new_text, self._new_style, record_undo=False)


class RemoveItemsCommand(QUndoCommand):
    """删除选中的设施或自由文字。撤销时按原位置放回。"""

    def __init__(self, canvas: ExportPreviewCanvas, payloads: list[object]) -> None:
        super().__init__("删除")
        self._canvas = canvas
        self._payloads = payloads

    def undo(self) -> None:
        self._canvas.restore_removed(self._payloads)

    def redo(self) -> None:
        self._canvas.remove_payloads(self._payloads)


class LineStyleCommand(QUndoCommand):
    """改一种线条的颜色和线宽。"""

    def __init__(
        self,
        canvas: ExportPreviewCanvas,
        key: str,
        old: LineStyle,
        new: LineStyle,
    ) -> None:
        super().__init__("线条样式")
        self._canvas = canvas
        self._key = key
        self._old = old
        self._new = new

    def undo(self) -> None:
        self._canvas.set_line_style(self._key, self._old.color, self._old.width, record_undo=False)

    def redo(self) -> None:
        self._canvas.set_line_style(self._key, self._new.color, self._new.width, record_undo=False)


class LegendSymbolCommand(QUndoCommand):
    """改非线条图例的名称和图标。"""

    def __init__(
        self,
        canvas: ExportPreviewCanvas,
        kind: str,
        old_label: str,
        old_path: str,
        new_label: str,
        new_path: str,
    ) -> None:
        super().__init__("编辑图例")
        self._canvas = canvas
        self._kind = kind
        self._old_label = old_label
        self._old_path = old_path
        self._new_label = new_label
        self._new_path = new_path

    def undo(self) -> None:
        self._canvas.set_legend_symbol(self._kind, self._old_label, self._old_path, record_undo=False)

    def redo(self) -> None:
        self._canvas.set_legend_symbol(self._kind, self._new_label, self._new_path, record_undo=False)


class LegendCellsCommand(QUndoCommand):
    """整表替换图例格子（删除、重排、改线条格属性）。"""

    def __init__(
        self,
        canvas: ExportPreviewCanvas,
        old_cells: list[LegendCell],
        new_cells: list[LegendCell],
        text: str = "编辑图例表",
    ) -> None:
        super().__init__(text)
        self._canvas = canvas
        self._old = list(old_cells)
        self._new = list(new_cells)

    def undo(self) -> None:
        self._canvas.replace_legend_cells(self._old, record_undo=False)

    def redo(self) -> None:
        self._canvas.replace_legend_cells(self._new, record_undo=False)


class AddLegendCellCommand(QUndoCommand):
    """在图例末尾追加一格。"""

    def __init__(self, canvas: ExportPreviewCanvas, cell: LegendCell) -> None:
        super().__init__("添加图例")
        self._canvas = canvas
        self._cell = cell
        self._before: list[LegendCell] | None = None

    def undo(self) -> None:
        if self._before is not None:
            self._canvas.replace_legend_cells(self._before, record_undo=False)

    def redo(self) -> None:
        self._before = list(self._canvas.legend_cells())
        self._canvas.append_legend_cell(self._cell, record_undo=False)


def _set_pos(item: object, pos: QPointF, *, as_user: bool) -> None:
    """把对象放到 ``pos``。``as_user`` 表示撤销/重做后是否仍算用户拖过。"""
    set_user = getattr(item, "set_user_pos", None)
    if as_user and callable(set_user):
        set_user(pos)
        return
    place = getattr(item, "place", None)
    if not as_user and callable(place):
        place(pos)
        return
    set_pos = getattr(item, "setPos", None)
    if callable(set_pos):
        set_pos(pos)
    if as_user:
        mark = getattr(item, "mark_moved", None) or getattr(item, "mark_user_moved", None)
        if callable(mark):
            mark()
    else:
        # 图面层：撤销回默认位时清掉「用户拖过」
        if hasattr(item, "_user_moved"):
            item._user_moved = False  # noqa: SLF001
