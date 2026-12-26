"""文件夹（含虚拟根）右键基本操作。"""

from __future__ import annotations

from pathlib import Path

from PySide6.QtGui import QAction
from PySide6.QtWidgets import QInputDialog, QMenu, QMessageBox

from fx.domain.reference_directory import spec_from_extra
from fx.core.vfs.service import ROOT_NODE_ID
from fx.ui.action_registry import ActionContext, ActionProvider
from fx.ui.actions.delete import add_delete_submenu
from fx.ui.dialogs.local_path_picker import pick_local_files, pick_local_folders
from fx.ui.icons import Icons
from fx.ui.user_preferences import read_file_conflict_strategy

__all__ = ["FolderBasicContextMenuProvider"]


class FolderBasicContextMenuProvider(ActionProvider):
    """
    文件夹（含虚拟根）右键基本操作：

    新建文件夹、导入文件、导入文件夹、刷新；非根节点另有重命名、删除。
    """

    @property
    def priority(self) -> int:
        return 200

    def applies_to(self, ctx: ActionContext) -> bool:
        if len(ctx.selected_nodes) != 1:
            return False
        return ctx.selected_nodes[0].is_folder

    def add_actions(self, menu: QMenu, ctx: ActionContext) -> None:
        w = ctx.host
        parent = ctx.selected_nodes[0]
        locked = ctx.structure_lock == "projection"
        reference_container = ctx.structure_lock == "reference" or spec_from_extra(parent.extra) is not None

        def _new_folder() -> None:
            name, ok = QInputDialog.getText(ctx.host, "新建文件夹", "文件夹名称:")
            if not ok or not name.strip():
                return
            try:
                dto = ctx.vfs.create_folder_resolving_name_conflict(
                    parent.id,
                    name.strip(),
                    read_file_conflict_strategy(),
                )
            except Exception as e:  # noqa: BLE001
                QMessageBox.warning(ctx.host, "失败", str(e))
                return
            if dto is None:
                QMessageBox.information(
                    ctx.host,
                    "新建文件夹",
                    "同级已存在同名项，当前全局策略为「跳过」，未创建新文件夹。",
                )
                return
            ctx.host.on_tree_node_created(parent.id, dto.id)

        def _import_file() -> None:
            paths = pick_local_files(ctx.host, "选择文件（可多选）", start_dir=Path.home())
            if not paths:
                return
            w.run_external_paths_import(paths, parent.id)

        def _import_folder() -> None:
            folders = pick_local_folders(ctx.host, "选择文件夹（可多选）", start_dir=Path.home())
            if not folders:
                return
            w.run_local_import_jobs([(folder, None) for folder in folders], parent.id)

        def _refresh() -> None:
            w.resync_tree_folders_for_ids([parent.id])

        def _import_data() -> None:
            w.run_data_import()

        def _rename() -> None:
            name, ok = QInputDialog.getText(ctx.host, "重命名", "新名称:", text=parent.name)
            if not ok or not name.strip() or name.strip() == parent.name:
                return
            try:
                ctx.vfs.rename(parent.id, name.strip())
            except Exception as e:  # noqa: BLE001
                QMessageBox.warning(ctx.host, "重命名失败", str(e))
                return
            ctx.host.on_tree_node_renamed(parent.id)

        if not locked and not reference_container:
            act_new = QAction("新建文件夹", w)
            act_new.setIcon(Icons.new_folder())
            act_new.triggered.connect(_new_folder)  # type: ignore[arg-type]
            menu.addAction(act_new)

            act_imp_f = QAction("导入文件", w)
            act_imp_f.setIcon(Icons.import_file())
            act_imp_f.setToolTip("从本机选择文件并复制到当前文件夹（不是空白新建）")
            act_imp_f.triggered.connect(_import_file)  # type: ignore[arg-type]
            menu.addAction(act_imp_f)

            act_imp_data = QAction("导入数据…", w)
            act_imp_data.setIcon(Icons.data_file())
            act_imp_data.triggered.connect(_import_data)  # type: ignore[arg-type]
            menu.addAction(act_imp_data)

            act_imp_d = QAction("导入文件夹", w)
            act_imp_d.setIcon(Icons.import_folder())
            act_imp_d.triggered.connect(_import_folder)  # type: ignore[arg-type]
            menu.addAction(act_imp_d)

        act_other = QAction("在另一侧打开", w)
        act_other.triggered.connect(lambda: w.open_node_in_other_pane(parent.id))
        menu.addAction(act_other)

        act_collapse = QAction("折叠全部", w)
        act_collapse.triggered.connect(lambda: w.collapse_tree_node_recursively(parent.id))
        menu.addAction(act_collapse)
        act_expand = QAction("展开全部", w)
        act_expand.triggered.connect(lambda: w.expand_tree_node_recursively(parent.id))
        menu.addAction(act_expand)

        act_ref = QAction("刷新", w)
        act_ref.setIcon(Icons.refresh())
        act_ref.triggered.connect(_refresh)  # type: ignore[arg-type]
        menu.addAction(act_ref)

        def _word_integrity() -> None:
            from fx.ui.docx_integrity_ui import run_word_integrity_for_folder

            run_word_integrity_for_folder(w, ctx.vfs, parent.id)

        act_word = QAction("校验 Word 文档…", w)
        act_word.setToolTip(
            "递归检查本子树内 .docx / .docm；损坏项在目录树中显示为红色图标；"
            "完成后可在「任务中心」查看逐文件结果"
        )
        act_word.triggered.connect(_word_integrity)  # type: ignore[arg-type]
        menu.addAction(act_word)

        def _cert_validity() -> None:
            from fx.features.certificates.presentation.scan_ui import run_cert_scan_for_folder

            run_cert_scan_for_folder(w, ctx.vfs, parent.id)

        act_cert = QAction("检查证件有效期…", w)
        act_cert.setToolTip(
            "递归识别本子树内的证件图片，判定已过期/即将过期/不合格；"
            "结果表与 Excel 报告（存放在被扫描目录同级），明细可在「任务中心」查看"
        )
        act_cert.triggered.connect(_cert_validity)  # type: ignore[arg-type]
        menu.addAction(act_cert)

        def _cert_info() -> None:
            from fx.features.certificates.presentation.info_extract_ui import run_cert_info_extract_for_folder

            run_cert_info_extract_for_folder(w, ctx.vfs, parent.id)

        act_cert_info = QAction("提取证件信息…", w)
        act_cert_info.setToolTip(
            "递归识别本子树内的证件，把姓名、身份证号、证书编号、单位、有效期等"
            "分列提取成 Excel（按证件类型各生成一个文件，存放在被扫描目录同级）"
        )
        act_cert_info.triggered.connect(_cert_info)  # type: ignore[arg-type]
        menu.addAction(act_cert_info)

        if parent.id != ROOT_NODE_ID and not locked:
            is_recycle_root = ctx.vfs.is_recycle_bin_root_folder(parent.id)
            if not is_recycle_root:
                act_ren = QAction("重命名", w)
                act_ren.setIcon(Icons.rename())
                act_ren.triggered.connect(_rename)  # type: ignore[arg-type]
                menu.addAction(act_ren)

                add_delete_submenu(menu, ctx, [parent])
