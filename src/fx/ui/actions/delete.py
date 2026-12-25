"""删除与软删除：把多选归并成深到浅的序列，逐节点提交并通知目录树。

父子同时选中时只操作祖先；每个节点删除成功后立刻通知树，最后只汇总一条状态栏提示。
"""

from __future__ import annotations

from collections.abc import Sequence

from PySide6.QtGui import QAction
from PySide6.QtWidgets import QMenu, QMessageBox

from fx.domain.dtos import NodeDTO
from fx.core.vfs.service import (
    FX_TRASHED_FROM_PARENT_ID_KEY,
    RECYCLE_BIN_FOLDER_NAME,
    ROOT_NODE_ID,
    VirtualFsService,
)
from fx.ui.action_registry import ActionContext, ActionProvider
from fx.presentation.ports.host import HostShell
from fx.ui.icons import Icons

__all__ = [
    "DeleteNodeProvider",
    "add_delete_submenu",
    "delete_nodes_with_confirm",
    "move_nodes_to_workspace_recycle_bin",
    "normalize_delete_targets",
    "restore_nodes_from_workspace_recycle_bin",
]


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


def _confirm_open_tabs(ctx: ActionContext, nodes: Sequence[NodeDTO]) -> bool:
    """删除前询问这些节点上未保存的页签。宿主没有内容区时直接放行。"""
    docs = getattr(ctx.host, "document_area", None)
    confirm = getattr(docs, "confirm_discard_for_nodes", None)
    if not callable(confirm):
        return True
    subtree: set[str] = set()
    for node in nodes:
        subtree.update(ctx.vfs.subtree_node_ids(node.id))
    return bool(confirm(frozenset(subtree)))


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


def _emit_delete_done_status(host: HostShell, deleted_names: list[str]) -> None:
    """删除成功后的状态栏提示（与 py-tplx 一致）。"""
    if not deleted_names:
        return
    if len(deleted_names) == 1:
        text = f"已删除: {deleted_names[0]}"
    else:
        text = f"已删除 {len(deleted_names)} 项"
    host.signals.status_message.emit(text, 3500)


def _emit_recycle_done_status(host: HostShell, moved_names: list[str]) -> None:
    """软删除（移到回收站）后的状态栏提示。"""
    if not moved_names:
        return
    if len(moved_names) == 1:
        text = f"已移到「{RECYCLE_BIN_FOLDER_NAME}」: {moved_names[0]}"
    else:
        text = f"已将 {len(moved_names)} 项移到「{RECYCLE_BIN_FOLDER_NAME}」"
    host.signals.status_message.emit(text, 3500)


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
    if not _confirm_open_tabs(ctx, ordered):
        return

    host = ctx.host
    bin_before = ctx.vfs.find_recycle_bin_folder()
    bin_dto = ctx.vfs.ensure_recycle_bin_folder()
    if bin_before is None:
        host.on_tree_node_created(ROOT_NODE_ID, bin_dto.id)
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
            host.on_tree_node_renamed(n.id)
        snap_bin_after = [c.id for c in ctx.vfs.list_children(bin_id)]
        try:
            new_row = snap_bin_after.index(n.id)
        except ValueError:
            host.resync_tree_folders_for_ids([bin_id, parent_id])
            continue
        host.on_tree_node_moved(
            parent_id,
            bin_id,
            n.id,
            old_row,
            new_row,
            snap_old,
            snap_bin_before,
        )
        moved_names.append(updated.name)

    _emit_recycle_done_status(host, moved_names)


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
    if not _confirm_open_tabs(ctx, ordered):
        return

    host = ctx.host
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
        host.on_tree_node_deleted(parent_id, n.id, row, subtree)

    _emit_delete_done_status(host, deleted_names)


def node_is_in_recycle_bin(vfs: VirtualFsService, node: NodeDTO) -> bool:
    """节点是否在回收站内（不含回收站系统文件夹本身）。"""
    bin_dto = vfs.find_recycle_bin_folder()
    if bin_dto is None or node.id == bin_dto.id:
        return False
    return node.parent_id == bin_dto.id or vfs.is_descendant(bin_dto.id, node.id)


def _emit_restore_done_status(host: HostShell, restored_names: list[str]) -> None:
    """还原成功后的状态栏提示。"""
    if not restored_names:
        return
    if len(restored_names) == 1:
        text = f"已还原: {restored_names[0]}"
    else:
        text = f"已还原 {len(restored_names)} 项"
    host.signals.status_message.emit(text, 3500)


def restore_nodes_from_workspace_recycle_bin(ctx: ActionContext, nodes: Sequence[NodeDTO]) -> None:
    """
    把回收站中的项移回原父节点。

    父子同时选中时只还原祖先；选中回收站内的子孙时，还原它在回收站下的那一层。
    """
    ordered = normalize_delete_targets(ctx.vfs, nodes)
    ordered = [n for n in ordered if node_is_in_recycle_bin(ctx.vfs, n)]
    if not ordered:
        return
    if len(ordered) == 1:
        message = f"还原「{ordered[0].name}」到原来的位置吗？"
    else:
        message = f"还原所选 {len(ordered)} 项到原来的位置吗？"
    reply = QMessageBox.question(
        ctx.host,
        "还原",
        message,
        QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
    )
    if reply != QMessageBox.StandardButton.Yes:
        return

    host = ctx.host
    bin_dto = ctx.vfs.find_recycle_bin_folder()
    if bin_dto is None:
        return
    restored_names: list[str] = []
    seen: set[str] = set()
    for n in ordered:
        current = ctx.vfs.get(n.id)
        if current is None or not node_is_in_recycle_bin(ctx.vfs, current):
            continue
        top = current
        while top.parent_id is not None and top.parent_id != bin_dto.id:
            parent = ctx.vfs.get(top.parent_id)
            if parent is None:
                break
            top = parent
        if top.id in seen:
            continue
        seen.add(top.id)
        parent_id = top.parent_id if top.parent_id is not None else ROOT_NODE_ID
        snap_old = ctx.vfs.ordered_child_ids(parent_id)
        try:
            old_row = snap_old.index(top.id)
        except ValueError:
            continue
        name_before = top.name
        extra = top.extra if isinstance(top.extra, dict) else {}
        origin_id = extra.get(FX_TRASHED_FROM_PARENT_ID_KEY)
        target_id = origin_id if isinstance(origin_id, str) and origin_id else ROOT_NODE_ID
        origin = ctx.vfs.get(target_id)
        if origin is None or not origin.is_folder or node_is_in_recycle_bin(ctx.vfs, origin):
            target_id = ROOT_NODE_ID
        snap_target_before = ctx.vfs.ordered_child_ids(target_id)
        try:
            restored = ctx.vfs.restore_node_from_recycle_bin(top.id)
        except Exception as e:  # noqa: BLE001
            QMessageBox.warning(ctx.host, "还原失败", str(e))
            continue
        if restored.name != name_before:
            host.on_tree_node_renamed(top.id)
        new_parent_id = restored.parent_id if restored.parent_id is not None else ROOT_NODE_ID
        snap_new = ctx.vfs.ordered_child_ids(new_parent_id)
        try:
            new_row = snap_new.index(top.id)
        except ValueError:
            host.resync_tree_folders_for_ids([bin_dto.id, new_parent_id, parent_id])
            restored_names.append(restored.name)
            continue
        snap_new_before = snap_target_before if new_parent_id == target_id else [
            child_id for child_id in snap_new if child_id != top.id
        ]
        host.on_tree_node_moved(
            parent_id,
            new_parent_id,
            top.id,
            old_row,
            new_row,
            snap_old,
            snap_new_before,
        )
        restored_names.append(restored.name)
    _emit_restore_done_status(host, restored_names)


def add_delete_submenu(menu: QMenu, ctx: ActionContext, targets: list[NodeDTO]) -> None:
    """
    「删除」下拉：回收站内提供还原，其余位置提供软删除与硬删除。

    虚拟文件存储在应用管理的目录树中，不提供操作系统回收站入口（无单一真实文件路径）。
    """
    if ctx.structure_lock == "projection":
        return
    w = ctx.host
    sub = QMenu("删除", w)
    sub.setIcon(Icons.delete())

    in_bin = bool(targets) and all(node_is_in_recycle_bin(ctx.vfs, n) for n in targets)

    def _recycle() -> None:
        move_nodes_to_workspace_recycle_bin(ctx, targets)

    def _restore() -> None:
        restore_nodes_from_workspace_recycle_bin(ctx, targets)

    def _shred() -> None:
        delete_nodes_with_confirm(ctx, targets)

    if in_bin:
        act_restore = QAction("还原", w)
        act_restore.triggered.connect(_restore)  # type: ignore[arg-type]
        sub.addAction(act_restore)
    else:
        act_recycle = QAction("移到回收站", w)
        act_recycle.triggered.connect(_recycle)  # type: ignore[arg-type]
        sub.addAction(act_recycle)

    act_shred = QAction("彻底删除…", w)
    act_shred.triggered.connect(_shred)  # type: ignore[arg-type]
    sub.addAction(act_shred)

    menu.addMenu(sub)


class DeleteNodeProvider(ActionProvider):
    """多选时的批量删除（单选由文件夹/文件基础菜单提供）。"""

    @property
    def priority(self) -> int:
        return 50

    def applies_to(self, ctx: ActionContext) -> bool:
        if ctx.structure_lock == "projection":
            return False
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

        def _restore() -> None:
            restore_nodes_from_workspace_recycle_bin(ctx, targets)

        def _shred() -> None:
            delete_nodes_with_confirm(ctx, targets)

        if all(node_is_in_recycle_bin(ctx.vfs, n) for n in targets):
            sub.addAction("还原", _restore)
        else:
            sub.addAction("移到回收站", _recycle)
        sub.addAction("彻底删除…", _shred)
        menu.addMenu(sub)
