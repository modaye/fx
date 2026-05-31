"""树上下文：Word 转 PDF、合并 Word / PDF（与 py-tplx 注册表项对齐的精简版）。"""

from __future__ import annotations

import shutil
import tempfile
import uuid
from collections.abc import Sequence
from pathlib import Path
from typing import Any

from PySide6.QtCore import QEventLoop, Qt
from PySide6.QtGui import QAction
from PySide6.QtWidgets import QFileDialog, QDialog, QMenu, QMessageBox, QProgressDialog

from fx.domain.dtos import NodeDTO
from fx.services.document_ops import merge_docx_files, merge_pdf_files
from fx.services.virtual_fs import ROOT_NODE_ID
from fx.ui.action_registry import ActionContext, ActionProvider
from fx.ui.dialogs.output_filename_dialog import OutputFilenameDialog
from fx.ui.icons import Icons
from fx.ui.system_open import write_temp_copy
from fx.ui.user_preferences import read_file_conflict_strategy, read_layer_double_pdf_dpi
from fx.ui.workers.docx2pdf_worker import Docx2PdfWorker
from fx.ui.workers.layer_double_pdf_worker import LayerDoublePdfWorker


def _emit_status(host: Any, text: str) -> None:
    sig = getattr(host, "_signals", None)
    if sig is not None:
        sig.status_message.emit(text, 4000)
    sb = getattr(host, "status_bar", None)
    if sb is not None and not sig:
        sb.show_info(text, 4000)


def _materialize_nodes(ctx: ActionContext, nodes: list[NodeDTO]) -> list[Path]:
    paths: list[Path] = []
    for n in nodes:
        data = ctx.vfs.read_file_bytes(n.id)
        paths.append(write_temp_copy(n.name, data, prefix="fx_docact_"))
    return paths


def _cleanup_temp(paths: list[Path]) -> None:
    for p in paths:
        try:
            if p.exists():
                p.unlink()
        except OSError:
            pass


def _merge_output_parent_id(ordered_for_merge: list[NodeDTO]) -> str:
    """
    合并结果写入的 VFS 父目录。

    若所选文件均在同一文件夹下，则输出到该文件夹；若跨目录，则落到与「合并顺序」
    中第一个文件相同的父目录（与深度+名称排序一致）。
    """
    parent_ids = {
        (n.parent_id if n.parent_id is not None else ROOT_NODE_ID) for n in ordered_for_merge
    }
    if len(parent_ids) == 1:
        return next(iter(parent_ids))
    first = ordered_for_merge[0]
    return first.parent_id if first.parent_id is not None else ROOT_NODE_ID


class ExportDocxPdfProvider(ActionProvider):
    """单选 .docx：docx2pdf 转 PDF（后台 QThread + 状态栏任务，不阻塞主界面）。"""

    @property
    def priority(self) -> int:
        return 62

    def applies_to(self, ctx: ActionContext) -> bool:
        if len(ctx.selected_nodes) != 1:
            return False
        n = ctx.selected_nodes[0]
        return n.is_file and n.name.lower().endswith(".docx")

    def add_actions(self, menu: QMenu, ctx: ActionContext) -> None:
        act = QAction("转换为PDF", ctx.host)
        act.setIcon(Icons.file_pdf())

        def _run() -> None:
            n = ctx.selected_nodes[0]
            parent_id = n.parent_id if n.parent_id is not None else ROOT_NODE_ID
            parent_node = ctx.vfs.get(parent_id)
            folder_label = parent_node.name if parent_node is not None else ""
            if parent_id == ROOT_NODE_ID:
                folder_label = "工作空间"

            default_name = Path(n.name).stem + ".pdf"
            dlg = OutputFilenameDialog(
                ctx.host,
                folder_display_name=folder_label,
                default_filename=default_name,
                suffix=".pdf",
                title="转换为PDF",
            )
            if dlg.exec() != QDialog.DialogCode.Accepted:
                return
            out_name = dlg.normalized_filename()
            if not out_name:
                return

            busy = getattr(ctx.host, "_docx2pdf_worker", None)
            if busy is not None and busy.isRunning():
                QMessageBox.information(
                    ctx.host,
                    "提示",
                    "已有 PDF 转换任务进行中，请等待完成后再试。",
                )
                return

            work_dir = Path(tempfile.mkdtemp(prefix="fx_pdf_"))
            docx_temp = write_temp_copy(
                n.name,
                ctx.vfs.read_file_bytes(n.id),
                prefix="fx_docx2pdf_",
            )
            target_pdf = work_dir / out_name
            task_id = f"docx2pdf-{uuid.uuid4().hex[:10]}"
            sb = getattr(ctx.host, "status_bar", None)
            if sb is not None:
                sb.start_task(
                    task_id,
                    "转换为PDF（docx2pdf）",
                    total=0,
                    current=0,
                    status_text="排队…",
                )

            worker = Docx2PdfWorker(docx_temp, target_pdf, parent=ctx.host)
            setattr(ctx.host, "_docx2pdf_worker", worker)
            setattr(ctx.host, "_docx2pdf_task_id", task_id)
            setattr(ctx.host, "_docx2pdf_cancel_cleanup", None)

            def _cleanup_files() -> None:
                shutil.rmtree(work_dir, ignore_errors=True)
                try:
                    docx_temp.unlink(missing_ok=True)
                except OSError:
                    pass

            def on_progress(_cur: int, _total: int, msg: str) -> None:
                if sb is not None:
                    sb.update_task(task_id, status_text=msg)
                _emit_status(ctx.host, msg)

            setattr(ctx.host, "_docx2pdf_cancel_cleanup", _cleanup_files)

            def on_failed(msg: str) -> None:
                setattr(ctx.host, "_docx2pdf_worker", None)
                setattr(ctx.host, "_docx2pdf_task_id", None)
                setattr(ctx.host, "_docx2pdf_cancel_cleanup", None)
                worker.deleteLater()
                if sb is not None:
                    sb.fail_task(task_id, msg)
                _cleanup_files()
                QMessageBox.warning(ctx.host, "转换失败", msg)

            def on_finished_ok(_pdf_path: str) -> None:
                setattr(ctx.host, "_docx2pdf_worker", None)
                setattr(ctx.host, "_docx2pdf_task_id", None)
                setattr(ctx.host, "_docx2pdf_cancel_cleanup", None)
                worker.deleteLater()
                try:
                    data = Path(_pdf_path).read_bytes()
                    dto = ctx.vfs.write_file_resolving_name_conflict(
                        parent_id,
                        out_name,
                        data,
                        conflict=read_file_conflict_strategy(),
                    )
                    if dto is None:
                        if sb is not None:
                            sb.finish_task(task_id, status_text="未写入（同名跳过）")
                        QMessageBox.information(
                            ctx.host,
                            "提示",
                            "未写入：同名文件已存在，且当前全局设置为「跳过」",
                        )
                        return
                    if sb is not None:
                        sb.finish_task(task_id, status_text=f"已生成 {out_name}")
                    QMessageBox.information(ctx.host, "完成", f"已生成：{out_name}")
                    _emit_status(ctx.host, f"已转换 PDF：{out_name}")
                    notify = getattr(ctx.host, "on_tree_node_created", None)
                    if callable(notify):
                        notify(parent_id, dto.id)
                    else:
                        refresh = getattr(ctx.host, "refresh_tree", None)
                        if callable(refresh):
                            refresh()
                except Exception as e:  # noqa: BLE001
                    if sb is not None:
                        sb.fail_task(task_id, str(e))
                    QMessageBox.warning(ctx.host, "写入失败", str(e))
                finally:
                    _cleanup_files()

            worker.progress.connect(on_progress)
            worker.failed.connect(on_failed)
            worker.finished_ok.connect(on_finished_ok)
            worker.start()

        act.triggered.connect(_run)  # type: ignore[arg-type]
        menu.addAction(act)


class ExportDocxDoubleLayerPdfProvider(ActionProvider):
    """
    单选 .docx：通过 ``layer`` 子项目生成双层 PDF（图像层 + OCR 透明文本层）。

    依赖本机 Word、PaddleOCR-json 及 ``layer`` 包内配置的可执行路径；耗时通常长于普通 docx2pdf。
    """

    @property
    def priority(self) -> int:
        # 高于普通「转换为PDF」，使相关菜单项相邻且双层选项更靠前
        return 63

    def applies_to(self, ctx: ActionContext) -> bool:
        if len(ctx.selected_nodes) != 1:
            return False
        n = ctx.selected_nodes[0]
        return n.is_file and n.name.lower().endswith(".docx")

    def add_actions(self, menu: QMenu, ctx: ActionContext) -> None:
        act = QAction("转换为双层 PDF…", ctx.host)
        act.setIcon(Icons.file_pdf())

        def _run() -> None:
            n = ctx.selected_nodes[0]
            parent_id = n.parent_id if n.parent_id is not None else ROOT_NODE_ID
            parent_node = ctx.vfs.get(parent_id)
            folder_label = parent_node.name if parent_node is not None else ""
            if parent_id == ROOT_NODE_ID:
                folder_label = "工作空间"

            default_name = Path(n.name).stem + ".pdf"
            dlg = OutputFilenameDialog(
                ctx.host,
                folder_display_name=folder_label,
                default_filename=default_name,
                suffix=".pdf",
                title="转换为双层 PDF",
            )
            if dlg.exec() != QDialog.DialogCode.Accepted:
                return
            out_name = dlg.normalized_filename()
            if not out_name:
                return

            busy = getattr(ctx.host, "_layer_double_pdf_worker", None)
            if busy is not None and busy.isRunning():
                QMessageBox.information(
                    ctx.host,
                    "提示",
                    "已有双层 PDF 转换任务进行中，请等待完成后再试。",
                )
                return

            work_dir = Path(tempfile.mkdtemp(prefix="fx_layerpdf_"))
            docx_temp = write_temp_copy(
                n.name,
                ctx.vfs.read_file_bytes(n.id),
                prefix="fx_layer_double_",
            )
            target_pdf = work_dir / out_name
            task_id = f"layer-pdf-{uuid.uuid4().hex[:10]}"
            sb = getattr(ctx.host, "status_bar", None)
            if sb is not None:
                sb.start_task(
                    task_id,
                    "转换为双层 PDF（layer）",
                    total=LayerDoublePdfWorker.STAGE_TOTAL,
                    current=0,
                    status_text="排队…",
                )

            worker = LayerDoublePdfWorker(
                docx_temp,
                target_pdf,
                dpi=read_layer_double_pdf_dpi(),
                parent=ctx.host,
            )
            setattr(ctx.host, "_layer_double_pdf_worker", worker)
            setattr(ctx.host, "_layer_pdf_task_id", task_id)

            def _cleanup_files() -> None:
                shutil.rmtree(work_dir, ignore_errors=True)
                try:
                    docx_temp.unlink(missing_ok=True)
                except OSError:
                    pass

            setattr(ctx.host, "_layer_pdf_cancel_cleanup", _cleanup_files)

            def on_progress(cur: int, total: int, msg: str) -> None:
                if sb is not None:
                    sb.update_task(
                        task_id,
                        current=cur,
                        total=total,
                        status_text=msg,
                    )
                _emit_status(ctx.host, msg)

            def on_failed(msg: str) -> None:
                setattr(ctx.host, "_layer_double_pdf_worker", None)
                setattr(ctx.host, "_layer_pdf_task_id", None)
                setattr(ctx.host, "_layer_pdf_cancel_cleanup", None)
                worker.deleteLater()
                if sb is not None:
                    sb.fail_task(task_id, msg)
                _cleanup_files()
                QMessageBox.warning(ctx.host, "转换失败", msg)

            def on_finished_ok(_pdf_path: str) -> None:
                setattr(ctx.host, "_layer_double_pdf_worker", None)
                setattr(ctx.host, "_layer_pdf_task_id", None)
                setattr(ctx.host, "_layer_pdf_cancel_cleanup", None)
                worker.deleteLater()
                try:
                    data = Path(_pdf_path).read_bytes()
                    dto = ctx.vfs.write_file_resolving_name_conflict(
                        parent_id,
                        out_name,
                        data,
                        conflict=read_file_conflict_strategy(),
                    )
                    if dto is None:
                        if sb is not None:
                            sb.finish_task(
                                task_id,
                                status_text="未写入（同名跳过）",
                                current=LayerDoublePdfWorker.STAGE_TOTAL,
                                total=LayerDoublePdfWorker.STAGE_TOTAL,
                            )
                        QMessageBox.information(
                            ctx.host,
                            "提示",
                            "未写入：同名文件已存在，且当前全局设置为「跳过」",
                        )
                        return
                    if sb is not None:
                        sb.finish_task(
                            task_id,
                            status_text=f"已生成 {out_name}",
                            current=LayerDoublePdfWorker.STAGE_TOTAL,
                            total=LayerDoublePdfWorker.STAGE_TOTAL,
                        )
                    QMessageBox.information(ctx.host, "完成", f"已生成双层 PDF：{out_name}")
                    _emit_status(ctx.host, f"已生成双层 PDF：{out_name}")
                    notify = getattr(ctx.host, "on_tree_node_created", None)
                    if callable(notify):
                        notify(parent_id, dto.id)
                    else:
                        refresh = getattr(ctx.host, "refresh_tree", None)
                        if callable(refresh):
                            refresh()
                except Exception as e:  # noqa: BLE001
                    if sb is not None:
                        sb.fail_task(task_id, str(e))
                    QMessageBox.warning(ctx.host, "写入失败", str(e))
                finally:
                    _cleanup_files()

            worker.progress.connect(on_progress)
            worker.failed.connect(on_failed)
            worker.finished_ok.connect(on_finished_ok)
            worker.start()

        act.triggered.connect(_run)  # type: ignore[arg-type]
        menu.addAction(act)


class MergeDocxProvider(ActionProvider):
    """多选 .docx：合并为一个文档（docxcompose）；输出到虚拟目录（仅输入文件名，无系统另存为）。"""

    @property
    def priority(self) -> int:
        return 61

    def applies_to(self, ctx: ActionContext) -> bool:
        if len(ctx.selected_nodes) < 2:
            return False
        return all(n.is_file and n.name.lower().endswith(".docx") for n in ctx.selected_nodes)

    def add_actions(self, menu: QMenu, ctx: ActionContext) -> None:
        act = QAction("合并 Word 文档…", ctx.host)
        act.setIcon(Icons.file_docx())

        def _run() -> None:
            ordered = sorted(
                ctx.selected_nodes,
                key=lambda n: (ctx.vfs.node_depth(n.id), n.name.lower()),
            )
            parent_id = _merge_output_parent_id(ordered)
            parent_node = ctx.vfs.get(parent_id)
            folder_label = parent_node.name if parent_node is not None else ""
            if parent_id == ROOT_NODE_ID:
                folder_label = "工作空间"

            dlg = OutputFilenameDialog(
                ctx.host,
                folder_display_name=folder_label,
                default_filename="merged.docx",
                suffix=".docx",
                title="合并 Word",
            )
            if dlg.exec() != QDialog.DialogCode.Accepted:
                return
            out_name = dlg.normalized_filename()
            if not out_name:
                return

            work_dir = Path(tempfile.mkdtemp(prefix="fx_merge_docx_"))
            out_path = work_dir / out_name
            temps: list[Path] = []
            try:
                temps = _materialize_nodes(ctx, ordered)
                merge_docx_files(temps, out_path, progress=lambda s: _emit_status(ctx.host, s))
                data = out_path.read_bytes()
                dto = ctx.vfs.write_file_resolving_name_conflict(
                    parent_id,
                    out_name,
                    data,
                    conflict=read_file_conflict_strategy(),
                )
                if dto is None:
                    QMessageBox.information(
                        ctx.host,
                        "提示",
                        "未写入：同名文件已存在，且当前全局设置为「跳过」",
                    )
                    return
                QMessageBox.information(ctx.host, "完成", f"已生成：{out_name}")
                _emit_status(ctx.host, f"已合并 Word：{out_name}")
                notify = getattr(ctx.host, "on_tree_node_created", None)
                if callable(notify):
                    notify(parent_id, dto.id)
                else:
                    refresh = getattr(ctx.host, "refresh_tree", None)
                    if callable(refresh):
                        refresh()
            except Exception as e:  # noqa: BLE001
                QMessageBox.warning(ctx.host, "合并失败", str(e))
            finally:
                _cleanup_temp(temps)
                shutil.rmtree(work_dir, ignore_errors=True)

        act.triggered.connect(_run)  # type: ignore[arg-type]
        menu.addAction(act)


class MergePdfProvider(ActionProvider):
    """多选 .pdf：按深度与名称排序后合并；输出到虚拟目录（仅输入文件名，无系统另存为）。"""

    @property
    def priority(self) -> int:
        return 60

    def applies_to(self, ctx: ActionContext) -> bool:
        if len(ctx.selected_nodes) < 2:
            return False
        return all(n.is_file and n.name.lower().endswith(".pdf") for n in ctx.selected_nodes)

    def add_actions(self, menu: QMenu, ctx: ActionContext) -> None:
        act = QAction("合并 PDF…", ctx.host)
        act.setIcon(Icons.file_pdf())

        def _run() -> None:
            ordered = sorted(
                ctx.selected_nodes,
                key=lambda n: (ctx.vfs.node_depth(n.id), n.name.lower()),
            )
            parent_id = _merge_output_parent_id(ordered)
            parent_node = ctx.vfs.get(parent_id)
            folder_label = parent_node.name if parent_node is not None else ""
            if parent_id == ROOT_NODE_ID:
                folder_label = "工作空间"

            dlg = OutputFilenameDialog(
                ctx.host,
                folder_display_name=folder_label,
                default_filename="merged.pdf",
                suffix=".pdf",
                title="合并 PDF",
            )
            if dlg.exec() != QDialog.DialogCode.Accepted:
                return
            out_name = dlg.normalized_filename()
            if not out_name:
                return

            work_dir = Path(tempfile.mkdtemp(prefix="fx_merge_pdf_"))
            out_path = work_dir / out_name
            temps: list[Path] = []
            try:
                temps = _materialize_nodes(ctx, ordered)
                merge_pdf_files(temps, out_path, progress=lambda s: _emit_status(ctx.host, s))
                data = out_path.read_bytes()
                dto = ctx.vfs.write_file_resolving_name_conflict(
                    parent_id,
                    out_name,
                    data,
                    conflict=read_file_conflict_strategy(),
                )
                if dto is None:
                    QMessageBox.information(
                        ctx.host,
                        "提示",
                        "未写入：同名文件已存在，且当前全局设置为「跳过」",
                    )
                    return
                QMessageBox.information(ctx.host, "完成", f"已生成：{out_name}")
                _emit_status(ctx.host, f"已合并 PDF：{out_name}")
                notify = getattr(ctx.host, "on_tree_node_created", None)
                if callable(notify):
                    notify(parent_id, dto.id)
                else:
                    refresh = getattr(ctx.host, "refresh_tree", None)
                    if callable(refresh):
                        refresh()
            except Exception as e:  # noqa: BLE001
                QMessageBox.warning(ctx.host, "合并失败", str(e))
            finally:
                _cleanup_temp(temps)
                shutil.rmtree(work_dir, ignore_errors=True)

        act.triggered.connect(_run)  # type: ignore[arg-type]
        menu.addAction(act)


def _unique_disk_path(out_dir: Path, filename: str) -> Path:
    """在目录下生成不与已存在文件冲突的目标路径。"""
    p = out_dir / filename
    if not p.exists():
        return p
    stem = Path(filename).stem
    suf = Path(filename).suffix
    for i in range(2, 10_000):
        cand = out_dir / f"{stem} ({i}){suf}"
        if not cand.exists():
            return cand
    return out_dir / f"{stem}_{uuid.uuid4().hex[:8]}{suf}"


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


def collect_files_for_folder_export(vfs: Any, folder_root: NodeDTO) -> list[tuple[NodeDTO, Path]]:
    """收集文件夹子树内全部文件及相对路径。"""
    out: list[tuple[NodeDTO, Path]] = []
    for nid in vfs.subtree_node_ids(folder_root.id):
        if nid == folder_root.id:
            continue
        node = vfs.get(nid)
        if node is None or not node.is_file:
            continue
        rel = vfs_relative_path_within_folder(vfs, node.id, folder_root.id)
        out.append((node, rel))
    out.sort(key=lambda t: str(t[1]).lower())
    return out


def folder_export_disk_label(folder_root: NodeDTO) -> str:
    """另存为时在本机目标目录下使用的子文件夹名称。"""
    if folder_root.id == ROOT_NODE_ID:
        return "工作空间"
    return folder_root.name


def resolve_folder_export_base(dest_parent: Path, folder_root: NodeDTO) -> Path:
    """
    在用户选择的本机目录下，为单次导出的文件夹根解析目标子目录路径。

    始终在 ``dest_parent`` 下创建以该文件夹命名的子目录（重名时自动加序号），
    再将子树内文件写入该子目录，而不是把内容直接摊平到 ``dest_parent``。
    """
    return _unique_disk_path(dest_parent, folder_export_disk_label(folder_root))


def export_folders_to_local_disk(vfs: Any, folder_roots: Sequence[NodeDTO], host: Any) -> None:
    """将若干文件夹子树另存到用户选择的本机目录（每个根文件夹对应一个子目录）。"""
    roots = normalize_folder_export_roots(vfs, list(folder_roots))
    if not roots:
        QMessageBox.information(host, "另存为", "没有可另存为的文件夹。")
        return

    dest_parent = QFileDialog.getExistingDirectory(host, "另存为", str(Path.home()))
    if not dest_parent:
        return
    out_dir = Path(dest_parent)

    tasks: list[tuple[NodeDTO, Path]] = []
    export_bases: list[Path] = []
    for root in roots:
        base = resolve_folder_export_base(out_dir, root)
        base.mkdir(parents=True, exist_ok=True)
        export_bases.append(base)
        for node, rel in collect_files_for_folder_export(vfs, root):
            dest = base / rel
            tasks.append((node, dest))

    if not tasks:
        QMessageBox.information(host, "另存为", "所选文件夹下没有可保存的文件。")
        return

    dlg = QProgressDialog("正在另存为…", "取消", 0, len(tasks), host)
    dlg.setWindowTitle("另存为")
    dlg.setWindowModality(Qt.WindowModality.WindowModal)
    dlg.setMinimumDuration(0)

    n_ok = 0
    for i, (node, dest) in enumerate(tasks):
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
            dest.write_bytes(data)
        except OSError as e:
            QMessageBox.warning(host, "写入失败", f"{dest}\n{e}")
            continue
        n_ok += 1

    dlg.setValue(len(tasks))
    if len(roots) == 1:
        summary = f"已保存 {n_ok} / {len(tasks)} 个文件到本机：\n{export_bases[0]}"
    else:
        summary = (
            f"已从 {len(roots)} 个文件夹保存 {n_ok} / {len(tasks)} 个文件到本机：\n{out_dir}"
        )
    QMessageBox.information(host, "另存为", summary)
    _emit_status(host, f"已另存为 {n_ok} 个文件到本机")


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


def _multi_files_valid(ctx: ActionContext) -> bool:
    nodes = list(ctx.selected_nodes)
    if len(nodes) < 2:
        return False
    if not all(n.is_file for n in nodes):
        return False
    return not any(ctx.vfs.is_recycle_bin_root_folder(n.id) for n in nodes)


def _all_docx_like_for_multi(nodes: Sequence[NodeDTO]) -> bool:
    return all(n.name.lower().endswith((".docx", ".docm")) for n in nodes)


def _blocking_docx_to_pdf(host: Any, docx: Path, pdf: Path) -> None:
    loop = QEventLoop()
    err: list[str] = []
    worker = Docx2PdfWorker(docx, pdf, parent=host)

    def _ok(_p: str) -> None:
        loop.quit()

    def _fail(m: str) -> None:
        err.append(m)
        loop.quit()

    worker.finished_ok.connect(_ok)
    worker.failed.connect(_fail)
    worker.start()
    loop.exec()
    worker.wait(120_000)
    if err:
        raise RuntimeError(err[0])


def _blocking_docx_to_double_pdf(host: Any, docx: Path, pdf: Path, dpi: int) -> None:
    loop = QEventLoop()
    err: list[str] = []
    worker = LayerDoublePdfWorker(docx, pdf, dpi=dpi, parent=host)

    def _ok(_p: str) -> None:
        loop.quit()

    def _fail(m: str) -> None:
        err.append(m)
        loop.quit()

    worker.finished_ok.connect(_ok)
    worker.failed.connect(_fail)
    worker.start()
    loop.exec()
    worker.wait(600_000)
    if err:
        raise RuntimeError(err[0])


def default_pdf_output_name(source_filename: str) -> str:
    """由 Word 源文件名推导默认可选 PDF 名称（与单选对话框默认值一致）。"""
    return Path(source_filename).stem + ".pdf"


def _notify_vfs_file_created(host: Any, parent_id: str, file_id: str) -> None:
    notify = getattr(host, "on_tree_node_created", None)
    if callable(notify):
        notify(parent_id, file_id)


def batch_convert_docx_to_pdf_in_vfs(
    ctx: ActionContext,
    nodes: Sequence[NodeDTO],
    *,
    double_layer: bool = False,
) -> None:
    """
    多选 Word：依次转换并在**各源文件所在虚拟目录**写入 PDF。

    输出名固定为 ``源文件名去扩展名 + .pdf``，不重名对话框；冲突按全局「文件名冲突」策略处理。
    """
    host = ctx.host
    ordered = sorted(nodes, key=lambda x: x.name.lower())
    if not ordered:
        return

    if double_layer:
        busy = getattr(host, "_layer_double_pdf_worker", None)
        if busy is not None and busy.isRunning():
            QMessageBox.information(
                host,
                "提示",
                "已有双层 PDF 转换任务进行中，请等待完成后再试。",
            )
            return

    title = "转换为双层 PDF" if double_layer else "转换为 PDF"
    dlg = QProgressDialog(f"正在{title}…", "取消", 0, len(ordered), host)
    dlg.setWindowTitle(title)
    dlg.setWindowModality(Qt.WindowModality.WindowModal)
    dlg.setMinimumDuration(0)

    work_dir = Path(tempfile.mkdtemp(prefix="fx_batchpdf_"))
    docx_temps: list[Path] = []
    conflict = read_file_conflict_strategy()
    n_ok = 0
    n_skip = 0
    created: list[tuple[str, str]] = []

    try:
        dpi = read_layer_double_pdf_dpi()
        for i, n in enumerate(ordered):
            dlg.setValue(i)
            dlg.setLabelText(n.name)
            if dlg.wasCanceled():
                break
            parent_id = n.parent_id if n.parent_id is not None else ROOT_NODE_ID
            out_name = default_pdf_output_name(n.name)
            try:
                data = ctx.vfs.read_file_bytes(n.id)
            except Exception as e:  # noqa: BLE001
                QMessageBox.warning(host, "读取失败", f"{n.name}\n{e}")
                continue
            docx_t = write_temp_copy(n.name, data, prefix="fx_batch_docx_")
            docx_temps.append(docx_t)
            pdf_temp = work_dir / f"{uuid.uuid4().hex}.pdf"
            if double_layer:
                _blocking_docx_to_double_pdf(host, docx_t, pdf_temp, dpi)
            else:
                _blocking_docx_to_pdf(host, docx_t, pdf_temp)
            pdf_bytes = pdf_temp.read_bytes()
            dto = ctx.vfs.write_file_resolving_name_conflict(
                parent_id,
                out_name,
                pdf_bytes,
                conflict=conflict,
            )
            if dto is None:
                n_skip += 1
                continue
            n_ok += 1
            created.append((parent_id, dto.id))
        dlg.setValue(len(ordered))
    except Exception as e:  # noqa: BLE001
        QMessageBox.warning(host, "转换失败", str(e))
        return
    finally:
        for p in docx_temps:
            try:
                p.unlink(missing_ok=True)
            except OSError:
                pass
        shutil.rmtree(work_dir, ignore_errors=True)

    for parent_id, file_id in created:
        _notify_vfs_file_created(host, parent_id, file_id)
    if not created:
        refresh = getattr(host, "refresh_tree", None)
        if callable(refresh):
            refresh()

    parts: list[str] = []
    if n_ok:
        parts.append(f"已生成 {n_ok} 个 PDF")
    if n_skip:
        parts.append(f"跳过 {n_skip} 个（同名且策略为「跳过」）")
    if dlg.wasCanceled() and (n_ok or n_skip):
        parts.append("（用户已取消后续项）")
    if not parts:
        if dlg.wasCanceled():
            return
        QMessageBox.information(host, title, "没有可写入的 PDF。")
        return
    summary = "；".join(parts) + "，已写入各文件所在目录。"
    QMessageBox.information(host, "完成", summary)
    _emit_status(host, summary)


class MultiFileLocalActionsProvider(ActionProvider):
    """
    多选普通文件：另存到本机目录。

    多选且全部为 Word（.docx/.docm）时，另提供「转换为 PDF」「转换为双层 PDF」，
    与单选相同写入各源文件所在虚拟目录，并按全局文件名冲突策略处理输出名（不弹输出名对话框）。
    """

    @property
    def priority(self) -> int:
        return 59

    def applies_to(self, ctx: ActionContext) -> bool:
        return _multi_files_valid(ctx)

    def add_actions(self, menu: QMenu, ctx: ActionContext) -> None:
        w = ctx.host
        nodes = [n for n in ctx.selected_nodes if n.is_file]
        all_docx = _all_docx_like_for_multi(nodes)

        def _export_local() -> None:
            d = QFileDialog.getExistingDirectory(w, "另存为", str(Path.home()))
            if not d:
                return
            out_dir = Path(d)
            n_ok = 0
            for n in sorted(nodes, key=lambda x: x.name.lower()):
                try:
                    data = ctx.vfs.read_file_bytes(n.id)
                except Exception as e:  # noqa: BLE001
                    QMessageBox.warning(w, "读取失败", f"{n.name}\n{e}")
                    continue
                dest = _unique_disk_path(out_dir, n.name)
                try:
                    dest.write_bytes(data)
                except OSError as e:
                    QMessageBox.warning(w, "写入失败", f"{dest.name}\n{e}")
                    continue
                n_ok += 1
            QMessageBox.information(w, "另存为", f"已保存 {n_ok} / {len(nodes)} 个文件到本机：\n{out_dir}")

        act_export = QAction(f"另存为… ({len(nodes)})", w)
        act_export.setIcon(Icons.save())
        act_export.setToolTip("将所选文件按原名（重名自动加序号）另存到所选的本机文件夹")
        act_export.triggered.connect(_export_local)  # type: ignore[arg-type]
        menu.addAction(act_export)

        if not all_docx:
            return

        def _to_pdf_vfs() -> None:
            batch_convert_docx_to_pdf_in_vfs(ctx, nodes, double_layer=False)

        act_pdf = QAction(f"转换为 PDF ({len(nodes)})", w)
        act_pdf.setIcon(Icons.file_pdf())
        act_pdf.setToolTip(
            "将所选 Word 依次转为 PDF，写入各文件所在目录；"
            "输出名为「源文件名.pdf」，冲突按「设置 → 文件名冲突」处理。"
        )
        act_pdf.triggered.connect(_to_pdf_vfs)  # type: ignore[arg-type]
        menu.addAction(act_pdf)

        def _to_double_vfs() -> None:
            batch_convert_docx_to_pdf_in_vfs(ctx, nodes, double_layer=True)

        act_dbl = QAction(f"转换为双层 PDF ({len(nodes)})", w)
        act_dbl.setIcon(Icons.file_pdf())
        act_dbl.setToolTip(
            "将所选 Word 依次转为双层 PDF，写入各文件所在目录；"
            "输出名与冲突策略同「转换为 PDF」。"
        )
        act_dbl.triggered.connect(_to_double_vfs)  # type: ignore[arg-type]
        menu.addAction(act_dbl)


__all__ = [
    "ExportDocxDoubleLayerPdfProvider",
    "ExportDocxPdfProvider",
    "FolderExportProvider",
    "MergeDocxProvider",
    "MergePdfProvider",
    "MultiFileLocalActionsProvider",
    "batch_convert_docx_to_pdf_in_vfs",
    "collect_files_for_folder_export",
    "default_pdf_output_name",
    "export_folders_to_local_disk",
    "normalize_folder_export_roots",
]
