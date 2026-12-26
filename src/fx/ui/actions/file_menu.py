"""文件节点右键基本操作：打开、另存为、重命名、删除。"""

from __future__ import annotations

from pathlib import Path

from PySide6.QtGui import QAction
from PySide6.QtWidgets import QFileDialog, QInputDialog, QMenu, QMessageBox

from fx.domain.windows_filename import sanitize_windows_filename, windows_filename_problem
from fx.ui.action_registry import ActionContext, ActionProvider
from fx.ui.actions.delete import add_delete_submenu
from fx.ui.icons import Icons
from fx.ui.save_dialog_filters import build_qfile_save_filters
from fx.ui.shell_reveal import reveal_file_in_os_file_manager
from fx.ui.user_preferences import read_save_as_reveal_in_explorer

__all__ = ["FileBasicContextMenuProvider"]


class FileBasicContextMenuProvider(ActionProvider):
    """
    文件节点基本菜单。

    「打开」：先将内容写入本地临时文件，再按系统默认关联打开（Windows 为 ``os.startfile``）。
    其余：另存为、重命名、删除。
    """

    @property
    def priority(self) -> int:
        return 200

    def applies_to(self, ctx: ActionContext) -> bool:
        if len(ctx.selected_nodes) != 1:
            return False
        return ctx.selected_nodes[0].is_file

    def add_actions(self, menu: QMenu, ctx: ActionContext) -> None:
        w = ctx.host
        node = ctx.selected_nodes[0]

        def _open_default() -> None:
            """导出临时副本后，由系统按文件关联启动默认程序；同文件已打开则复用并聚焦。"""
            ctx.host.open_node_with_system_default(node.id)

        def _save_as() -> None:
            safe_name = sanitize_windows_filename(node.name, fallback="未命名")
            filters = build_qfile_save_filters(safe_name)
            path_str, _ = QFileDialog.getSaveFileName(
                ctx.host,
                "另存为",
                str(Path.home() / safe_name),
                filters,
            )
            if not path_str:
                return
            out_path = Path(path_str)
            src_suffix = Path(safe_name).suffix
            if src_suffix and not out_path.suffix:
                out_path = out_path.with_suffix(src_suffix)
            problem = windows_filename_problem(out_path.name)
            if problem:
                QMessageBox.warning(ctx.host, "无法保存", problem)
                return
            try:
                data = ctx.vfs.read_file_bytes(node.id)
                out_path.write_bytes(data)
            except Exception as e:  # noqa: BLE001
                QMessageBox.warning(ctx.host, "保存失败", str(e))
                return
            QMessageBox.information(ctx.host, "另存为", f"已保存到本机：\n{out_path}")
            if read_save_as_reveal_in_explorer():
                try:
                    reveal_file_in_os_file_manager(out_path)
                except OSError:
                    pass

        def _rename() -> None:
            name, ok = QInputDialog.getText(ctx.host, "重命名", "新名称:", text=node.name)
            if not ok or not name.strip() or name.strip() == node.name:
                return
            try:
                ctx.vfs.rename(node.id, name.strip())
            except Exception as e:  # noqa: BLE001
                QMessageBox.warning(ctx.host, "重命名失败", str(e))
                return
            ctx.host.on_tree_node_renamed(node.id)

        act_open = QAction("打开", w)
        act_open.setStatusTip("用系统默认程序打开；同一文件已打开时复用临时副本并尝试聚焦")
        act_open.setToolTip(
            "先将工作区文件写入临时路径，再按系统已关联的默认应用程序打开。"
            "若该文件已在外部打开，将复用同一临时文件并尝试聚焦，避免开出多份副本。"
        )
        act_open.setIcon(Icons.open_default())
        act_open.triggered.connect(_open_default)  # type: ignore[arg-type]
        menu.addAction(act_open)

        act_other = QAction("在另一侧打开", w)
        act_other.triggered.connect(lambda: ctx.host.open_node_in_other_pane(node.id))
        menu.addAction(act_other)

        act_save = QAction("另存为…", w)
        act_save.setIcon(Icons.save())
        act_save.triggered.connect(_save_as)  # type: ignore[arg-type]
        menu.addAction(act_save)

        if ctx.structure_lock == "projection":
            return

        act_ren = QAction("重命名", w)
        act_ren.setIcon(Icons.rename())
        act_ren.triggered.connect(_rename)  # type: ignore[arg-type]
        menu.addAction(act_ren)

        add_delete_submenu(menu, ctx, [node])
