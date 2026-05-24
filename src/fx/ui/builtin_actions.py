"""内置菜单：通用树操作 + 按扩展名/MIME 的示例动作。"""

from __future__ import annotations

from collections.abc import Sequence
from pathlib import Path

from PySide6.QtGui import QAction
from PySide6.QtWidgets import QDialog, QFileDialog, QInputDialog, QMenu, QMessageBox

from fx.domain.dtos import NodeDTO
from fx.services.excel_metadata import is_workbook_filename
from fx.services.local_import_filters import should_skip_local_import_filename
from fx.services.template_library import TemplateLibraryService
from fx.services.virtual_fs import (
    RECYCLE_BIN_FOLDER_NAME,
    ROOT_NODE_ID,
    VirtualFsService,
)
from fx.ui.action_registry import ActionContext, ActionProvider, ActionRegistry
from fx.ui.dialogs.new_from_template_dialog import NewFromTemplateDialog
from fx.ui.dialogs.excel_sheet_picker import pick_excel_visible_sheets
from fx.ui.document_action_providers import (
    ExportDocxDoubleLayerPdfProvider,
    ExportDocxPdfProvider,
    FolderExportProvider,
    MergeDocxProvider,
    MergePdfProvider,
    MultiFileLocalActionsProvider,
)
from fx.ui.icons import Icons
from fx.ui.save_dialog_filters import build_qfile_save_filters
from fx.ui.shell_reveal import reveal_file_in_os_file_manager
from fx.ui.system_open import open_local_default, write_temp_copy
from fx.ui.user_preferences import read_file_conflict_strategy, read_save_as_reveal_in_explorer


def _notify_created(host: object, parent_id: str, child_id: str) -> None:
    if hasattr(host, "on_tree_node_created"):
        host.on_tree_node_created(parent_id, child_id)  # type: ignore[attr-defined]


def _notify_import(host: object, parent_id: str, result: NodeDTO) -> None:
    if hasattr(host, "on_tree_import_finished"):
        host.on_tree_import_finished(parent_id, result)  # type: ignore[attr-defined]


def _notify_deleted(host: object, parent_id: str, child_id: str, row: int, subtree: frozenset[str]) -> None:
    if hasattr(host, "on_tree_node_deleted"):
        host.on_tree_node_deleted(parent_id, child_id, row, subtree)  # type: ignore[attr-defined]


def _notify_tree_node_moved(
    host: object,
    old_parent_id: str,
    new_parent_id: str,
    child_id: str,
    old_row: int,
    new_row: int,
    snapshot_old_parent_kids: list[str],
    snapshot_new_parent_kids_before: list[str],
) -> None:
    if hasattr(host, "on_tree_node_moved"):
        host.on_tree_node_moved(  # type: ignore[attr-defined]
            old_parent_id,
            new_parent_id,
            child_id,
            old_row,
            new_row,
            snapshot_old_parent_kids,
            snapshot_new_parent_kids_before,
        )


def _notify_renamed(host: object, node_id: str) -> None:
    if hasattr(host, "on_tree_node_renamed"):
        host.on_tree_node_renamed(node_id)  # type: ignore[attr-defined]


def _notify_tree_decoration_refresh(host: object, node_id: str) -> None:
    """节点 ``extra`` 等影响图标的数据变更后，刷新树中对应项。"""
    m = getattr(host, "_model", None)
    if m is not None and hasattr(m, "notify_file_content_synced"):
        m.notify_file_content_synced(node_id)  # type: ignore[attr-defined]


def _is_under_selected_kept_ancestor(
    vfs: VirtualFsService,
    node: NodeDTO,
    selected_ids: set[str],
    kept_ids: set[str],
) -> bool:
    """若某已选祖先已纳入删除列表，则跳过其子孙项（与 py-tplx ``_normalize_nodes_for_deletion`` 一致）。"""
    cur_id: str | None = node.parent_id
    while cur_id and cur_id != ROOT_NODE_ID:
        if cur_id in selected_ids and cur_id in kept_ids:
            return True
        parent = vfs.get(cur_id)
        if parent is None:
            break
        cur_id = parent.parent_id
    return False


def normalize_delete_targets(vfs: VirtualFsService, nodes: Sequence[NodeDTO]) -> list[NodeDTO]:
    """
    剔除根节点，并去掉已被所选上级目录覆盖的子节点；返回按深度从深到浅的删除顺序。

    与 ``py_tplx.ui.panels.file_tree_panel._normalize_nodes_for_deletion`` 行为对齐。
    """
    filtered = [n for n in nodes if n.id != ROOT_NODE_ID]
    if not filtered:
        return []
    selected_ids = {n.id for n in filtered}
    shallow_first = sorted(filtered, key=lambda x: vfs.node_depth(x.id))
    kept: list[NodeDTO] = []
    kept_ids: set[str] = set()
    for n in shallow_first:
        if _is_under_selected_kept_ancestor(vfs, n, selected_ids, kept_ids):
            continue
        kept.append(n)
        kept_ids.add(n.id)
    return sorted(kept, key=lambda x: -vfs.node_depth(x.id))


def _emit_delete_done_status(host: object, deleted_names: list[str]) -> None:
    """删除成功后的状态栏提示（与 py-tplx 一致）。"""
    if not deleted_names:
        return
    if len(deleted_names) == 1:
        text = f"已删除: {deleted_names[0]}"
    else:
        text = f"已删除 {len(deleted_names)} 项"
    sig = getattr(host, "signals", None)
    if sig is not None:
        sig.status_message.emit(text, 3500)
    elif hasattr(host, "_on_app_status_message"):
        host._on_app_status_message(text, 3500)  # type: ignore[attr-defined]


def _emit_recycle_done_status(host: object, moved_names: list[str]) -> None:
    """软删除（移到回收站）后的状态栏提示。"""
    if not moved_names:
        return
    if len(moved_names) == 1:
        text = f"已移到「{RECYCLE_BIN_FOLDER_NAME}」: {moved_names[0]}"
    else:
        text = f"已将 {len(moved_names)} 项移到「{RECYCLE_BIN_FOLDER_NAME}」"
    sig = getattr(host, "signals", None)
    if sig is not None:
        sig.status_message.emit(text, 3500)
    elif hasattr(host, "_on_app_status_message"):
        host._on_app_status_message(text, 3500)  # type: ignore[attr-defined]


def move_nodes_to_workspace_recycle_bin(ctx: ActionContext, nodes: Sequence[NodeDTO]) -> None:
    """
    将节点移到根目录下自动维护的「回收站」文件夹（软删除）。

    与 :func:`delete_nodes_with_confirm` 使用相同的归并规则（父子多选时只移动祖先）。
    """
    ordered = normalize_delete_targets(ctx.vfs, nodes)
    if not ordered:
        return

    if len(ordered) == 1:
        n0 = ordered[0]
        kind = "文件夹及其所有内容" if n0.is_folder else "文件"
        message = (
            f"将「{n0.name}」（{kind}）移到「{RECYCLE_BIN_FOLDER_NAME}」吗？\n"
            "之后可在回收站中继续浏览，或使用「删除 → 彻底删除」真正移除。"
        )
    else:
        dir_count = sum(1 for n in ordered if n.is_folder)
        file_count = len(ordered) - dir_count
        message = (
            f"将所选 {len(ordered)} 项移到「{RECYCLE_BIN_FOLDER_NAME}」吗？"
            f"（含 {dir_count} 个文件夹、{file_count} 个文件）\n"
            "之后可在回收站中继续浏览，或使用「删除 → 彻底删除」真正移除。"
        )

    reply = QMessageBox.question(
        ctx.host,
        "移到回收站",
        message,
        QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
    )
    if reply != QMessageBox.StandardButton.Yes:
        return

    bin_before = ctx.vfs.find_recycle_bin_folder()
    bin_dto = ctx.vfs.ensure_recycle_bin_folder()
    if bin_before is None:
        _notify_created(ctx.host, ROOT_NODE_ID, bin_dto.id)
    bin_id = bin_dto.id
    moved_names: list[str] = []
    for n in ordered:
        if ctx.vfs.get(n.id) is None:
            continue
        parent_id = n.parent_id if n.parent_id is not None else ROOT_NODE_ID
        snap_old = ctx.vfs.ordered_child_ids(parent_id)
        try:
            old_row = snap_old.index(n.id)
        except ValueError:
            continue
        snap_bin_before = [c.id for c in ctx.vfs.list_children(bin_id)]
        name_before = n.name
        try:
            ctx.vfs.move_node_to_recycle_bin(n.id)
        except Exception as e:  # noqa: BLE001
            QMessageBox.warning(ctx.host, "移到回收站失败", str(e))
            continue
        updated = ctx.vfs.get(n.id)
        if updated is None:
            continue
        if updated.name != name_before:
            _notify_renamed(ctx.host, n.id)
        snap_bin_after = [c.id for c in ctx.vfs.list_children(bin_id)]
        try:
            new_row = snap_bin_after.index(n.id)
        except ValueError:
            resync = getattr(ctx.host, "resync_tree_folders_for_ids", None)
            if callable(resync):
                resync([bin_id, parent_id])
            elif hasattr(ctx.host, "refresh_tree"):
                ctx.host.refresh_tree()  # type: ignore[attr-defined]
            continue
        _notify_tree_node_moved(
            ctx.host,
            parent_id,
            bin_id,
            n.id,
            old_row,
            new_row,
            snap_old,
            snap_bin_before,
        )
        moved_names.append(updated.name)

    _emit_recycle_done_status(ctx.host, moved_names)


def _add_delete_submenu(menu: QMenu, ctx: ActionContext, targets: list[NodeDTO]) -> None:
    """
    「删除」下拉：软删除（移到回收站）与硬删除。

    虚拟文件存储在应用管理的目录树中，不提供操作系统回收站入口（无单一真实文件路径）。
    """
    w = ctx.host
    sub = QMenu("删除", w)
    sub.setIcon(Icons.delete())

    def _recycle() -> None:
        move_nodes_to_workspace_recycle_bin(ctx, targets)

    def _shred() -> None:
        delete_nodes_with_confirm(ctx, targets)

    act_recycle = QAction("移到回收站", w)
    act_recycle.triggered.connect(_recycle)  # type: ignore[arg-type]
    sub.addAction(act_recycle)

    act_shred = QAction("彻底删除…", w)
    act_shred.triggered.connect(_shred)  # type: ignore[arg-type]
    sub.addAction(act_shred)

    menu.addMenu(sub)


def delete_nodes_with_confirm(ctx: ActionContext, nodes: Sequence[NodeDTO]) -> None:
    """
    经确认后删除节点；文案与交互对齐 py-tplx 文件树（单选含类型说明，多选含文件夹/文件计数）。

    若同时选中父子目录，仅对祖先执行删除（子项由 ``normalize_delete_targets`` 归并）。
    """
    if not nodes:
        return
    ordered = normalize_delete_targets(ctx.vfs, nodes)
    if not ordered:
        return

    if len(ordered) == 1:
        n0 = ordered[0]
        kind = "文件夹及其所有内容" if n0.is_folder else "文件"
        message = (
            f"确定要删除「{n0.name}」（{kind}）吗？\n"
            "此操作不可恢复。"
        )
    else:
        dir_count = sum(1 for n in ordered if n.is_folder)
        file_count = len(ordered) - dir_count
        message = (
            f"确定要删除所选 {len(ordered)} 项吗？\n"
            f"其中包含 {dir_count} 个文件夹、{file_count} 个文件。\n"
            "此操作不可恢复。"
        )

    reply = QMessageBox.question(
        ctx.host,
        "确认删除",
        message,
        QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
    )
    if reply != QMessageBox.StandardButton.Yes:
        return

    deleted_names: list[str] = []
    for n in ordered:
        if ctx.vfs.get(n.id) is None:
            continue
        parent_id = n.parent_id if n.parent_id is not None else ROOT_NODE_ID
        kids = ctx.vfs.ordered_child_ids(parent_id)
        try:
            row = kids.index(n.id)
        except ValueError:
            continue
        subtree = ctx.vfs.subtree_node_ids(n.id)
        try:
            ctx.vfs.delete_subtree(n.id)
        except Exception as e:  # noqa: BLE001
            QMessageBox.warning(ctx.host, "删除失败", str(e))
            continue
        deleted_names.append(n.name)
        _notify_deleted(ctx.host, parent_id, n.id, row, subtree)

    _emit_delete_done_status(ctx.host, deleted_names)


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
            _notify_created(ctx.host, parent.id, dto.id)

        def _import_file() -> None:
            path, _ = QFileDialog.getOpenFileName(ctx.host, "选择文件", str(Path.home()))
            if not path:
                return
            p = Path(path)
            if should_skip_local_import_filename(p.name):
                QMessageBox.information(
                    ctx.host,
                    "导入",
                    "已忽略以 ~$ 开头的 Office 临时锁文件，无需导入。",
                )
                return
            excel_sheets: list[str] | None = None
            if is_workbook_filename(p.name):
                picked = pick_excel_visible_sheets(ctx.host, p)
                if picked is None:
                    return
                excel_sheets = picked
            if hasattr(w, "run_local_import_jobs"):
                w.run_local_import_jobs([(p, excel_sheets)], parent.id)  # type: ignore[attr-defined]
                return
            try:
                dto = ctx.vfs.import_local_path(
                    p,
                    parent.id,
                    excel_visible_sheets=excel_sheets,
                    conflict=read_file_conflict_strategy(),
                )
            except Exception as e:  # noqa: BLE001
                QMessageBox.warning(ctx.host, "导入失败", str(e))
                return
            if dto is None:
                QMessageBox.information(ctx.host, "导入", "已跳过：存在同名文件或不可覆盖的同名项。")
                return
            _notify_import(ctx.host, parent.id, dto)

        def _import_folder() -> None:
            d = QFileDialog.getExistingDirectory(ctx.host, "选择文件夹", str(Path.home()))
            if not d:
                return
            if hasattr(w, "run_local_import_jobs"):
                w.run_local_import_jobs([(Path(d), None)], parent.id)  # type: ignore[attr-defined]
                return
            try:
                dto = ctx.vfs.import_local_path(Path(d), parent.id, conflict=read_file_conflict_strategy())
            except Exception as e:  # noqa: BLE001
                QMessageBox.warning(ctx.host, "导入失败", str(e))
                return
            _notify_import(ctx.host, parent.id, dto)

        def _refresh() -> None:
            resync = getattr(w, "resync_tree_folders_for_ids", None)
            if callable(resync):
                resync([parent.id])
            elif hasattr(w, "refresh_tree"):
                w.refresh_tree()  # type: ignore[attr-defined]

        def _import_data() -> None:
            fn = getattr(w, "_on_import_data", None)
            if callable(fn):
                fn()

        def _rename() -> None:
            name, ok = QInputDialog.getText(ctx.host, "重命名", "新名称:", text=parent.name)
            if not ok or not name.strip() or name.strip() == parent.name:
                return
            try:
                ctx.vfs.rename(parent.id, name.strip())
            except Exception as e:  # noqa: BLE001
                QMessageBox.warning(ctx.host, "重命名失败", str(e))
                return
            _notify_renamed(ctx.host, parent.id)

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

        act_collapse = QAction("折叠全部", w)
        act_collapse.triggered.connect(lambda: w.collapse_tree_node_recursively(parent.id))  # type: ignore[attr-defined]
        menu.addAction(act_collapse)
        act_expand = QAction("展开全部", w)
        act_expand.triggered.connect(lambda: w.expand_tree_node_recursively(parent.id))  # type: ignore[attr-defined]
        menu.addAction(act_expand)

        act_ref = QAction("刷新", w)
        act_ref.setIcon(Icons.refresh())
        act_ref.triggered.connect(_refresh)  # type: ignore[arg-type]
        menu.addAction(act_ref)

        def _word_integrity() -> None:
            import uuid

            from PySide6.QtCore import Qt
            from PySide6.QtWidgets import QApplication, QProgressDialog

            from fx.domain.vfs_node_extra import (
                DOCX_INTEGRITY_CORRUPT,
                DOCX_INTEGRITY_OK,
                FX_DOCX_INTEGRITY_KEY,
            )
            from fx.services.docx_integrity import (
                DocxIntegrityTaskResult,
                collect_docx_files_in_subtree,
                is_docx_bytes_healthy,
            )
            from fx.ui.generation_task_center import GenerationTaskCenter

            nodes = collect_docx_files_in_subtree(ctx.vfs, parent.id)
            if not nodes:
                QMessageBox.information(w, "Word 文件校验", "当前文件夹子树中没有 .docx / .docm 文件。")
                return

            folder_label = GenerationTaskCenter.vfs_node_display_path(ctx.vfs, parent.id) or parent.name
            total = len(nodes)
            start_fn = getattr(w, "start_docx_integrity_task", None)
            if callable(start_fn):
                task_id = start_fn(folder_label=folder_label, total=total)
            else:
                task_id = str(uuid.uuid4())

            dlg = QProgressDialog("正在校验 Word 文档…", "取消", 0, total, w)
            dlg.setWindowTitle("Word 文件校验")
            dlg.setWindowModality(Qt.WindowModality.WindowModal)
            dlg.setMinimumDuration(0)

            ok_n = 0
            bad_n = 0
            processed = 0
            row_details: list[tuple[int, str, str]] = []
            row_node_ids: list[str | None] = []
            cancelled = False

            report_progress = getattr(w, "report_docx_integrity_progress", None)

            for i, n in enumerate(nodes):
                dlg.setValue(i)
                path_txt = GenerationTaskCenter.vfs_node_display_path(ctx.vfs, n.id) or n.name
                dlg.setLabelText(path_txt)
                if dlg.wasCanceled():
                    cancelled = True
                    break
                if callable(report_progress):
                    report_progress(task_id, i, total, path_txt)
                QApplication.processEvents()

                status = "损坏"
                healthy = False
                try:
                    data = ctx.vfs.read_file_bytes(n.id)
                    healthy = is_docx_bytes_healthy(data)
                except Exception:  # noqa: BLE001
                    healthy = False
                    status = "无法读取"

                if healthy:
                    ctx.vfs.merge_node_extra(n.id, {FX_DOCX_INTEGRITY_KEY: DOCX_INTEGRITY_OK})
                    ok_n += 1
                    status = "完好"
                else:
                    ctx.vfs.merge_node_extra(n.id, {FX_DOCX_INTEGRITY_KEY: DOCX_INTEGRITY_CORRUPT})
                    bad_n += 1
                _notify_tree_decoration_refresh(ctx.host, n.id)
                if not healthy:
                    row_details.append((len(row_details), status, path_txt))
                    row_node_ids.append(n.id)
                processed += 1

            dlg.setValue(total)
            result = DocxIntegrityTaskResult(
                folder_display_path=folder_label,
                total=total,
                processed=processed,
                ok_count=ok_n,
                bad_count=bad_n,
                cancelled=cancelled,
                row_details=row_details,
                row_detail_node_ids=row_node_ids,
            )
            complete_fn = getattr(w, "complete_docx_integrity_task", None)
            if callable(complete_fn):
                complete_fn(task_id, result)
            else:
                from fx.ui.generation_task_center import GenerationTaskCenter as _Gtc

                center = getattr(w, "_generation_task_center", None)
                if center is not None and isinstance(center, _Gtc):
                    center.on_task_started(task_id, "Word 文件校验", folder_label, total)
                    rec = center.get_record(task_id)
                    if rec is not None:
                        rec.task_kind = "docx_integrity"
                    center.on_task_finished(task_id, result)

            summary = (
                f"已处理 {processed} / {total} 个 Word 类文件。\n"
                f"完好: {ok_n}\n"
                f"损坏或无法打开: {bad_n}"
            )
            if bad_n > 0:
                summary += "\n\n异常文件完整路径已写入「任务中心」，可在下方查看。"
            elif processed >= total:
                summary += "\n\n未发现异常文件。"
            QMessageBox.information(w, "Word 文件校验", summary)

        act_word = QAction("校验 Word 文档…", w)
        act_word.setToolTip(
            "递归检查本子树内 .docx / .docm；损坏项在目录树中显示为红色图标；"
            "完成后可在「任务中心」查看逐文件结果"
        )
        act_word.triggered.connect(_word_integrity)  # type: ignore[arg-type]
        menu.addAction(act_word)

        if parent.id != ROOT_NODE_ID:
            is_recycle_root = ctx.vfs.is_recycle_bin_root_folder(parent.id)
            if not is_recycle_root:
                act_ren = QAction("重命名", w)
                act_ren.setIcon(Icons.rename())
                act_ren.triggered.connect(_rename)  # type: ignore[arg-type]
                menu.addAction(act_ren)

                _add_delete_submenu(menu, ctx, [parent])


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
            """导出临时副本后，由系统按文件关联启动默认程序（Windows: os.startfile）。"""
            try:
                data = ctx.vfs.read_file_bytes(node.id)
            except Exception as e:  # noqa: BLE001
                QMessageBox.warning(ctx.host, "读取失败", str(e))
                return
            tmp = write_temp_copy(node.name, data)
            try:
                open_local_default(tmp)
            except Exception as e:  # noqa: BLE001
                QMessageBox.warning(ctx.host, "打开失败", str(e))
                try:
                    tmp.unlink()
                except OSError:
                    pass
                return
            reg = getattr(ctx.host, "register_external_temp_open", None)
            if callable(reg):
                reg(node.id, tmp)

        def _save_as() -> None:
            filters = build_qfile_save_filters(node.name)
            path_str, _ = QFileDialog.getSaveFileName(
                ctx.host,
                "另存为",
                str(Path.home() / node.name),
                filters,
            )
            if not path_str:
                return
            out_path = Path(path_str)
            src_suffix = Path(node.name).suffix
            if src_suffix and not out_path.suffix:
                out_path = out_path.with_suffix(src_suffix)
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
            _notify_renamed(ctx.host, node.id)

        act_open = QAction("打开", w)
        act_open.setStatusTip("导出临时文件后使用系统默认程序打开（Windows 下为 os.startfile）")
        act_open.setToolTip(
            "先将虚拟文件写入临时路径，再按系统已关联的默认应用程序打开，"
            "等同于在资源管理器中双击该临时文件；在 Windows 上对应 os.startfile。"
        )
        act_open.setIcon(Icons.open_default())
        act_open.triggered.connect(_open_default)  # type: ignore[arg-type]
        menu.addAction(act_open)

        act_save = QAction("另存为…", w)
        act_save.setIcon(Icons.save())
        act_save.triggered.connect(_save_as)  # type: ignore[arg-type]
        menu.addAction(act_save)

        act_ren = QAction("重命名", w)
        act_ren.setIcon(Icons.rename())
        act_ren.triggered.connect(_rename)  # type: ignore[arg-type]
        menu.addAction(act_ren)

        _add_delete_submenu(menu, ctx, [node])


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
        return target_folder_id_for_child_create(ctx) is not None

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
            _notify_created(ctx.host, parent_id, dto.id)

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
            notify = getattr(ctx.host, "on_tree_import_finished", None)
            if callable(notify):
                notify(parent_id, dto)
            else:
                _notify_created(ctx.host, parent_id, dto.id)

        act = QAction("复制", w)
        act.triggered.connect(_copy)  # type: ignore[arg-type]
        menu.addAction(act)


class DeleteNodeProvider(ActionProvider):
    """多选时的批量删除（单选由文件夹/文件基础菜单提供）。"""

    @property
    def priority(self) -> int:
        return 50

    def applies_to(self, ctx: ActionContext) -> bool:
        if len(ctx.selected_nodes) <= 1:
            return False
        if any(ctx.vfs.is_recycle_bin_root_folder(n.id) for n in ctx.selected_nodes):
            return False
        return all(n.id != ROOT_NODE_ID for n in ctx.selected_nodes)

    def add_actions(self, menu: QMenu, ctx: ActionContext) -> None:
        w = ctx.host
        targets = normalize_delete_targets(ctx.vfs, ctx.selected_nodes)
        if not targets:
            return

        sub = QMenu(f"删除所选项 ({len(targets)})", w)
        sub.setIcon(Icons.delete())

        def _recycle() -> None:
            move_nodes_to_workspace_recycle_bin(ctx, targets)

        def _shred() -> None:
            delete_nodes_with_confirm(ctx, targets)

        sub.addAction("移到回收站", _recycle)
        sub.addAction("彻底删除…", _shred)
        menu.addMenu(sub)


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


def build_default_action_registry() -> ActionRegistry:
    reg = ActionRegistry()
    reg.register(FolderExportProvider())
    reg.register(FolderBasicContextMenuProvider())
    reg.register(FileBasicContextMenuProvider())
    reg.register(NewFileProvider())
    reg.register(CopyNodeProvider())
    reg.register(DeleteNodeProvider())
    reg.register(ExportDocxDoubleLayerPdfProvider())
    reg.register(ExportDocxPdfProvider())
    reg.register(MergeDocxProvider())
    reg.register(MergePdfProvider())
    reg.register(MultiFileLocalActionsProvider())
    reg.register(PythonFileActionProvider())
    return reg
