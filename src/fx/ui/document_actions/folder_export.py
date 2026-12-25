"""
树右键：把选中目录（含子树）按原相对路径批量导出到本机磁盘。
"""

from __future__ import annotations

from collections.abc import Sequence
from pathlib import Path
from typing import Any
from PySide6.QtCore import Qt
from PySide6.QtGui import QAction
from PySide6.QtWidgets import QFileDialog, QMenu, QMessageBox, QProgressDialog
from fx.domain.dtos import NodeDTO
from fx.domain.windows_filename import sanitize_windows_filename, sanitize_windows_relative_path
from fx.core.vfs.service import ROOT_NODE_ID
from fx.ui.action_registry import ActionContext, ActionProvider
from fx.presentation.ports.host import HostShell
from fx.ui.icons import Icons
from fx.ui.system_open import unique_disk_path

from fx.ui.document_actions.common import emit_status


def _is_under_selected_folder_ancestor(
    vfs: Any,
    node: NodeDTO,
    selected_ids: set[str],
    kept_folder_ids: set[str],
) -> bool:
    cur_id = node.parent_id
    while cur_id:
        if cur_id in kept_folder_ids:
            return True
        if cur_id in selected_ids and cur_id != node.id:
            return True
        parent = vfs.get(cur_id)
        if parent is None:
            break
        cur_id = parent.parent_id
    return False


def normalize_folder_export_roots(vfs: Any, nodes: Sequence[NodeDTO]) -> list[NodeDTO]:
    """
    多选文件夹时去掉已被上级所选文件夹覆盖的子文件夹，避免重复导出同一文件。

    含虚拟根 ``root``（导出整个工作空间子树）；排除系统回收站根目录。
    """
    filtered = [
        n
        for n in nodes
        if n.is_folder and not vfs.is_recycle_bin_root_folder(n.id)
    ]
    if not filtered:
        return []
    selected_ids = {n.id for n in filtered}
    shallow_first = sorted(filtered, key=lambda x: vfs.node_depth(x.id))
    kept: list[NodeDTO] = []
    kept_ids: set[str] = set()
    for n in shallow_first:
        if n.id != ROOT_NODE_ID and _is_under_selected_folder_ancestor(vfs, n, selected_ids, kept_ids):
            continue
        kept.append(n)
        kept_ids.add(n.id)
    return kept


def vfs_relative_path_within_folder(vfs: Any, file_node_id: str, folder_root_id: str) -> Path:
    """文件节点相对于导出根文件夹的相对路径（用于在本机重建目录结构）。"""
    parts: list[str] = []
    cur = vfs.get(file_node_id)
    while cur is not None and cur.id != folder_root_id:
        parts.append(cur.name)
        pid = cur.parent_id
        if pid is None:
            break
        cur = vfs.get(pid)
    parts.reverse()
    if not parts:
        n = vfs.get(file_node_id)
        return Path(n.name if n is not None else file_node_id)
    return Path(*parts)


def _projection_relative_path(vfs: Any, file_id: str, match_ids: set[str]) -> Path:
    """从匹配到的那一项算起，得到导出用的相对路径。"""
    parts: list[str] = []
    cur = vfs.get(file_id)
    guard = 0
    while cur is not None and guard < 64:
        parts.append(cur.name)
        if cur.id in match_ids:
            break
        parent_id = cur.parent_id
        cur = vfs.get(parent_id) if parent_id else None
        guard += 1
    parts.reverse()
    if not parts:
        node = vfs.get(file_id)
        return Path(node.name if node is not None else file_id)
    return Path(*parts)


def collect_files_for_folder_export(vfs: Any, folder_root: NodeDTO) -> list[tuple[NodeDTO, Path]]:
    """收集文件夹子树内全部文件及相对路径。引用目录导出匹配到的原文件。"""
    from fx.domain.reference_directory import spec_from_extra
    from fx.core.vfs.reference_directory import ReferenceDirectoryService

    service = ReferenceDirectoryService(vfs)
    spec = spec_from_extra(folder_root.extra)
    match_ids = {node.id for node in service.matches(spec)} if spec is not None else set()
    out: list[tuple[NodeDTO, Path]] = []
    for nid in service.content_node_ids(folder_root.id):
        if nid == folder_root.id:
            continue
        node = vfs.get(nid)
        if node is None or not node.is_file:
            continue
        if spec is None:
            rel = vfs_relative_path_within_folder(vfs, node.id, folder_root.id)
        else:
            rel = _projection_relative_path(vfs, node.id, match_ids)
        out.append((node, rel))
    out.sort(key=lambda t: str(t[1]).lower())
    return out


def folder_export_disk_label(folder_root: NodeDTO) -> str:
    """另存为时在本机目标目录下使用的子文件夹名称。"""
    if folder_root.id == ROOT_NODE_ID:
        return "工作空间"
    return sanitize_windows_filename(folder_root.name, fallback="文件夹")


def resolve_folder_export_base(dest_parent: Path, folder_root: NodeDTO) -> Path:
    """
    在用户选择的本机目录下，为单次导出的文件夹根解析目标子目录路径。

    始终在 ``dest_parent`` 下创建以该文件夹命名的子目录（重名时自动加序号），
    再将子树内文件写入该子目录，而不是把内容直接摊平到 ``dest_parent``。
    """
    return unique_disk_path(dest_parent, folder_export_disk_label(folder_root))


def export_folders_to_local_disk(vfs: Any, folder_roots: Sequence[NodeDTO], host: HostShell) -> None:
    """将若干文件夹子树另存到用户选择的本机目录（每个根文件夹对应一个子目录）。"""
    roots = normalize_folder_export_roots(vfs, list(folder_roots))
    if not roots:
        QMessageBox.information(host, "另存为", "没有可另存为的文件夹。")
        return

    dest_parent = QFileDialog.getExistingDirectory(host, "另存为", str(Path.home()))
    if not dest_parent:
        return
    out_dir = Path(dest_parent)

    tasks: list[tuple[NodeDTO, Path, bool]] = []
    export_bases: list[Path] = []
    for root in roots:
        base = resolve_folder_export_base(out_dir, root)
        base.mkdir(parents=True, exist_ok=True)
        export_bases.append(base)
        for node, rel in collect_files_for_folder_export(vfs, root):
            safe_rel = Path(sanitize_windows_relative_path(rel))
            tasks.append((node, base / safe_rel, safe_rel != rel))

    if not tasks:
        QMessageBox.information(host, "另存为", "所选文件夹下没有可保存的文件。")
        return

    dlg = QProgressDialog("正在另存为…", "取消", 0, len(tasks), host)
    dlg.setWindowTitle("另存为")
    dlg.setWindowModality(Qt.WindowModality.WindowModal)
    dlg.setMinimumDuration(0)

    n_ok = 0
    n_renamed = 0
    for i, (node, dest, renamed) in enumerate(tasks):
        dlg.setValue(i)
        try:
            rel_label = str(dest.relative_to(out_dir))
        except ValueError:
            rel_label = dest.name
        dlg.setLabelText(rel_label)
        if dlg.wasCanceled():
            break
        try:
            data = vfs.read_file_bytes(node.id)
        except Exception as e:  # noqa: BLE001
            QMessageBox.warning(host, "读取失败", f"{node.name}\n{e}")
            continue
        try:
            dest.parent.mkdir(parents=True, exist_ok=True)
            if dest.exists():
                dest = unique_disk_path(dest.parent, dest.name)
            dest.write_bytes(data)
        except OSError as e:
            QMessageBox.warning(host, "写入失败", f"{dest}\n{e}")
            continue
        n_ok += 1
        if renamed:
            n_renamed += 1

    dlg.setValue(len(tasks))
    if len(roots) == 1:
        summary = f"已保存 {n_ok} / {len(tasks)} 个文件到本机：\n{export_bases[0]}"
    else:
        summary = (
            f"已从 {len(roots)} 个文件夹保存 {n_ok} / {len(tasks)} 个文件到本机：\n{out_dir}"
        )
    if n_renamed:
        summary += (
            "\n\n部分文件名含有 Windows 不允许的字符（\\ / : * ? \" < > |），"
            "已替换为下划线后再保存。"
        )
    QMessageBox.information(host, "另存为", summary)
    emit_status(host, f"已另存为 {n_ok} 个文件到本机")


class FolderExportProvider(ActionProvider):
    """单选或多选文件夹：将子树内全部文件另存到本机（保留目录结构）。"""

    @property
    def priority(self) -> int:
        return 201

    def applies_to(self, ctx: ActionContext) -> bool:
        nodes = list(ctx.selected_nodes)
        if not nodes:
            return False
        if not all(n.is_folder for n in nodes):
            return False
        return not any(ctx.vfs.is_recycle_bin_root_folder(n.id) for n in nodes)

    def add_actions(self, menu: QMenu, ctx: ActionContext) -> None:
        w = ctx.host
        roots = normalize_folder_export_roots(ctx.vfs, ctx.selected_nodes)
        n_roots = len(roots)
        label = "另存为…" if n_roots <= 1 else f"另存为… ({n_roots} 个文件夹)"

        def _run() -> None:
            export_folders_to_local_disk(ctx.vfs, ctx.selected_nodes, w)

        act = QAction(label, w)
        act.setIcon(Icons.save())
        act.setToolTip(
            "在所选本机目录下为每个文件夹创建同名子目录，并将其内文件（含子文件夹）"
            "按相对路径写入；多选时已自动排除嵌套重复。"
        )
        act.triggered.connect(_run)  # type: ignore[arg-type]
        menu.addAction(act)
