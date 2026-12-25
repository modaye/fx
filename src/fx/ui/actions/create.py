"""在当前上下文中新建与复制节点。"""

from __future__ import annotations

from PySide6.QtGui import QAction
from PySide6.QtWidgets import QDialog, QMenu, QMessageBox

from fx.domain.reference_directory import spec_from_extra
from fx.core.workspace.template_library import TemplateLibraryService
from fx.core.vfs.service import ROOT_NODE_ID
from fx.ui.action_registry import ActionContext, ActionProvider
from fx.ui.dialogs.new_from_template_dialog import NewFromTemplateDialog
from fx.ui.icons import Icons
from fx.ui.user_preferences import read_file_conflict_strategy

__all__ = ["CopyNodeProvider", "NewFileProvider", "target_folder_id_for_child_create"]


def target_folder_id_for_child_create(ctx: ActionContext) -> str | None:
    """
    单选时，向「当前上下文」新建子文件应落位的文件夹 id。

    - 选中文件夹：在该文件夹下创建。
    - 选中文件：在该文件所在父文件夹下创建（与「输出到当前目录」一致，不打开保存对话框）。
    """
    if len(ctx.selected_nodes) != 1:
        return None
    n = ctx.selected_nodes[0]
    if n.is_folder:
        return n.id
    if n.is_file:
        return n.parent_id if n.parent_id is not None else ROOT_NODE_ID
    return None


class NewFileProvider(ActionProvider):
    """在树节点右键上下文中，从应用级模板库新建虚拟文件。"""

    @property
    def priority(self) -> int:
        return 99

    def applies_to(self, ctx: ActionContext) -> bool:
        if ctx.structure_lock in {"projection", "reference"}:
            return False
        parent_id = target_folder_id_for_child_create(ctx)
        if parent_id is None:
            return False
        parent = ctx.vfs.get(parent_id)
        return parent is None or spec_from_extra(parent.extra) is None

    def add_actions(self, menu: QMenu, ctx: ActionContext) -> None:
        w = ctx.host
        parent_id = target_folder_id_for_child_create(ctx)
        assert parent_id is not None

        def _new_file() -> None:
            dlg = NewFromTemplateDialog(ctx.host)
            if dlg.exec() != QDialog.DialogCode.Accepted:
                return
            svc = TemplateLibraryService()
            try:
                dto = ctx.vfs.write_file_resolving_name_conflict(
                    parent_id,
                    dlg.output_name(),
                    svc.read_template_bytes(dlg.template_id()),
                    conflict=read_file_conflict_strategy(),
                )
            except Exception as e:  # noqa: BLE001
                QMessageBox.warning(ctx.host, "失败", str(e))
                return
            if dto is None:
                QMessageBox.information(
                    ctx.host,
                    "从模板库新建文件",
                    "同级已存在同名项，当前全局策略为「跳过」，未创建新文件。",
                )
                return
            ctx.host.on_tree_node_created(parent_id, dto.id)

        act = QAction("从模板库新建文件", w)
        act.setToolTip("选择模板库中的模板，在当前文件夹创建副本")
        act.setIcon(Icons.new_file())
        act.triggered.connect(_new_file)  # type: ignore[arg-type]
        menu.addAction(act)


class CopyNodeProvider(ActionProvider):
    """复制单个文件或文件夹到同一父目录，自动使用 copy 命名规则。"""

    @property
    def priority(self) -> int:
        return 98

    def applies_to(self, ctx: ActionContext) -> bool:
        if ctx.structure_lock == "projection":
            return False
        if len(ctx.selected_nodes) != 1:
            return False
        n = ctx.selected_nodes[0]
        if n.id == ROOT_NODE_ID or ctx.vfs.is_recycle_bin_root_folder(n.id):
            return False
        return n.parent_id is not None

    def add_actions(self, menu: QMenu, ctx: ActionContext) -> None:
        w = ctx.host
        node = ctx.selected_nodes[0]
        parent_id = node.parent_id or ROOT_NODE_ID

        def _copy() -> None:
            try:
                dto = ctx.vfs.clone_node_to_parent(node.id, parent_id)
            except Exception as e:  # noqa: BLE001
                QMessageBox.warning(ctx.host, "复制失败", str(e))
                return
            ctx.host.on_tree_import_finished(parent_id, dto)

        act = QAction("复制", w)
        act.triggered.connect(_copy)  # type: ignore[arg-type]
        menu.addAction(act)
