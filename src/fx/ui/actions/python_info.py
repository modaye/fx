"""示例动作：按扩展名/MIME 为 Python 文件追加菜单项。"""

from __future__ import annotations

from PySide6.QtGui import QAction
from PySide6.QtWidgets import QMenu, QMessageBox

from fx.ui.action_registry import ActionContext, ActionProvider
from fx.ui.icons import Icons

__all__ = ["PythonFileActionProvider"]


class PythonFileActionProvider(ActionProvider):
    """示例：对 Python 文件提供额外动作（演示按类型注册）。"""

    @property
    def priority(self) -> int:
        return 20

    def applies_to(self, ctx: ActionContext) -> bool:
        if len(ctx.selected_nodes) != 1:
            return False
        n = ctx.selected_nodes[0]
        if not n.is_file:
            return False
        return n.name.endswith(".py") or n.mime_type == "text/x-python"

    def add_actions(self, menu: QMenu, ctx: ActionContext) -> None:
        w = ctx.host

        def _info() -> None:
            n = ctx.selected_nodes[0]
            QMessageBox.information(ctx.host, "Python 文件", f"节点: {n.name}\nMIME: {n.mime_type or '-'}")

        act = QAction("Python 信息…", w)
        act.setIcon(Icons.help_info())
        act.triggered.connect(_info)  # type: ignore[arg-type]
        menu.addAction(act)
