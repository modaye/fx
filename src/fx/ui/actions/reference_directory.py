"""在数据表上创建引用目录。"""

from __future__ import annotations

from PySide6.QtGui import QAction
from PySide6.QtWidgets import QDialog, QMenu, QMessageBox

from fx.services.reference_directory import ReferenceDirectoryService
from fx.services.virtual_fs import ROOT_NODE_ID, VirtualFsError
from fx.ui.action_registry import ActionContext, ActionProvider
from fx.ui.dialogs.reference_directory_dialog import ReferenceDirectoryDialog
from fx.ui.icons import Icons

_TABLE_SUFFIXES = (".xlsx", ".xlsm", ".csv", ".json", ".parquet")


class ReferenceDirectoryProvider(ActionProvider):
    """选中一张数据表时，用其中一列创建引用目录。"""

    @property
    def priority(self) -> int:
        return 190

    def applies_to(self, ctx: ActionContext) -> bool:
        if len(ctx.selected_nodes) != 1:
            return False
        node = ctx.selected_nodes[0]
        if not node.is_file:
            return False
        return node.name.lower().endswith(_TABLE_SUFFIXES)

    def add_actions(self, menu: QMenu, ctx: ActionContext) -> None:
        table = ctx.selected_nodes[0]

        def _create() -> None:
            try:
                dialog = ReferenceDirectoryDialog(
                    ctx.vfs,
                    table,
                    default_parent_id=ROOT_NODE_ID,
                    preferred_sheet_name=ctx.preferred_sheet_name,
                    parent=ctx.host.widget(),
                )
            except Exception as exc:  # noqa: BLE001
                QMessageBox.warning(ctx.host.widget(), "创建引用目录", f"无法读取这张表：\n{exc}")
                return
            if dialog.exec() != QDialog.DialogCode.Accepted:
                return
            try:
                created = ReferenceDirectoryService(ctx.vfs).create(
                    dialog.place_parent_id(),
                    dialog.directory_name(),
                    dialog.spec(),
                )
            except (VirtualFsError, Exception) as exc:  # noqa: BLE001
                QMessageBox.warning(ctx.host.widget(), "创建引用目录", str(exc))
                return
            parent_id = created.parent_id or ROOT_NODE_ID
            ctx.host.on_tree_node_created(parent_id, created.id)
            # 创建完成后定位到引用目录，避免还要在树里自己找。
            ctx.host.reveal_tree_node(created.id, open_node=True)

        action = QAction("创建引用目录…", ctx.host.widget())
        action.setIcon(Icons.reference_folder())
        action.setToolTip("按表格里对得上的那一列，在源文件夹里生成一个只读的动态目录")
        action.triggered.connect(_create)  # type: ignore[arg-type]
        menu.addAction(action)


__all__ = ["ReferenceDirectoryProvider"]
