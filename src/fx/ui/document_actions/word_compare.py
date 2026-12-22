"""树右键：选中恰好两份 Word，做正文比较并可唤起 Folio 比对预览。"""

from __future__ import annotations

from PySide6.QtGui import QAction
from PySide6.QtWidgets import QMenu, QMessageBox

from fx.ui.action_registry import ActionContext, ActionProvider
from fx.ui.dialogs.word_compare_dialog import run_word_compare_dialog
from fx.ui.icons import Icons

_WORD_SUFFIXES = (".docx", ".docm")


def _is_word_file(name: str) -> bool:
    lower = name.lower()
    return lower.endswith(_WORD_SUFFIXES)


class CompareDocxProvider(ActionProvider):
    """恰好两份 Word：第一份为原文，第二份为改稿。"""

    @property
    def priority(self) -> int:
        return 62

    def applies_to(self, ctx: ActionContext) -> bool:
        if len(ctx.selected_nodes) != 2:
            return False
        return all(n.is_file and _is_word_file(n.name) for n in ctx.selected_nodes)

    def add_actions(self, menu: QMenu, ctx: ActionContext) -> None:
        left, right = ctx.selected_nodes[0], ctx.selected_nodes[1]
        act = QAction("比较 Word 文档…", ctx.host)
        act.setIcon(Icons.file_docx())
        act.setToolTip(
            f"原文：{left.name}\n改稿：{right.name}\n"
            "文字比较与渲染预览都在本窗口完成。"
        )

        def _run() -> None:
            if left.id == right.id:
                QMessageBox.information(ctx.host.widget(), "提示", "请选择两份不同的 Word 文档。")
                return
            run_word_compare_dialog(ctx.host, ctx.vfs, left.id, right.id)

        act.triggered.connect(_run)  # type: ignore[arg-type]
        menu.addAction(act)

        swap = QAction("比较 Word 文档（交换左右）…", ctx.host)
        swap.setIcon(Icons.file_docx())

        def _run_swapped() -> None:
            run_word_compare_dialog(ctx.host, ctx.vfs, right.id, left.id)

        swap.triggered.connect(_run_swapped)  # type: ignore[arg-type]
        menu.addAction(swap)


__all__ = ["CompareDocxProvider"]
