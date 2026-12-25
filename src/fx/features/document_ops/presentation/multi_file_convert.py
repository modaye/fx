"""
树右键：多选文件批量转 PDF（普通 / 双层），产物写回各自父目录。
"""

from __future__ import annotations

import shutil
import tempfile
import uuid
from collections.abc import Sequence
from pathlib import Path
from PySide6.QtCore import QEventLoop, Qt
from PySide6.QtGui import QAction
from PySide6.QtWidgets import QFileDialog, QMenu, QMessageBox, QProgressDialog
from fx.domain.dtos import NodeDTO
from fx.domain.windows_filename import sanitize_windows_filename
from fx.core.vfs.service import ROOT_NODE_ID
from fx.ui.action_registry import ActionContext, ActionProvider
from fx.presentation.adapters.qt_task_runtime import LAYER_PDF_SLOT, attach_task_worker, exclusive_slot
from fx.presentation.ports.host import HostShell
from fx.ui.icons import Icons
from fx.ui.system_open import unique_disk_path, write_temp_copy
from fx.features.document_ops.presentation.prefs import (
    read_file_conflict_strategy,
    read_layer_double_pdf_dpi,
)
from fx.features.document_ops.presentation.docx2pdf_worker import Docx2PdfWorker
from fx.ui.workers.layer_double_pdf_worker import LayerDoublePdfWorker

from fx.ui.document_actions.common import (
    default_pdf_output_name,
    emit_status,
    is_office_double_pdf_source,
    is_office_plain_pdf_source,
    notify_vfs_file_created,
)


def _multi_files_valid(ctx: ActionContext) -> bool:
    nodes = list(ctx.selected_nodes)
    if len(nodes) < 2:
        return False
    if not all(n.is_file for n in nodes):
        return False
    return not any(ctx.vfs.is_recycle_bin_root_folder(n.id) for n in nodes)


def _all_office_for_plain_pdf(nodes: Sequence[NodeDTO]) -> bool:
    return all(n.is_file and is_office_plain_pdf_source(n.name) for n in nodes)


def _all_office_for_double_pdf(nodes: Sequence[NodeDTO]) -> bool:
    return all(n.is_file and is_office_double_pdf_source(n.name) for n in nodes)


def _blocking_docx_to_pdf(host: HostShell, docx: Path, pdf: Path) -> None:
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
    attach_task_worker(host, worker, name="转换为 PDF", workspace_bound=True)
    worker.start()
    loop.exec()
    worker.wait(120_000)
    if err:
        raise RuntimeError(err[0])


def _blocking_docx_to_double_pdf(host: HostShell, docx: Path, pdf: Path, dpi: int) -> None:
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
    attach_task_worker(host, worker, name="转换为双层 PDF", workspace_bound=True)
    worker.start()
    loop.exec()
    worker.wait(600_000)
    if err:
        raise RuntimeError(err[0])


def batch_convert_docx_to_pdf_in_vfs(
    ctx: ActionContext,
    nodes: Sequence[NodeDTO],
    *,
    double_layer: bool = False,
) -> None:
    """
    多选 Office/Word：依次转换并在**各源文件所在虚拟目录**写入 PDF。

    - 普通 PDF：适用于 Word / Excel。
    - 双层 PDF：适用于 Word / Excel（layer）。

    输出名固定为 ``源文件名去扩展名 + .pdf``，不重名对话框；冲突按全局「文件名冲突」策略处理。
    """
    host = ctx.host
    ordered = sorted(nodes, key=lambda x: x.name.lower())
    if not ordered:
        return

    if double_layer:
        slot = exclusive_slot(host, LAYER_PDF_SLOT)
        if slot is not None and slot.is_running():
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
    source_temps: list[Path] = []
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
            source_t = write_temp_copy(n.name, data, prefix="fx_batch_office_")
            source_temps.append(source_t)
            pdf_temp = work_dir / f"{uuid.uuid4().hex}.pdf"
            if double_layer:
                _blocking_docx_to_double_pdf(host, source_t, pdf_temp, dpi)
            else:
                _blocking_docx_to_pdf(host, source_t, pdf_temp)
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
        for p in source_temps:
            try:
                p.unlink(missing_ok=True)
            except OSError:
                pass
        shutil.rmtree(work_dir, ignore_errors=True)

    for parent_id, file_id in created:
        notify_vfs_file_created(host, parent_id, file_id)
    if not created:
        host.refresh_tree()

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
    emit_status(host, summary)


class MultiFileLocalActionsProvider(ActionProvider):
    """
    多选普通文件：另存到本机目录。

    多选且全部为 Word/Excel 时，另提供「转换为 PDF」与「转换为双层 PDF」。
    输出写入各源文件所在虚拟目录，并按全局文件名冲突策略处理输出名。
    """

    @property
    def priority(self) -> int:
        return 59

    def applies_to(self, ctx: ActionContext) -> bool:
        return _multi_files_valid(ctx)

    def add_actions(self, menu: QMenu, ctx: ActionContext) -> None:
        w = ctx.host
        nodes = [n for n in ctx.selected_nodes if n.is_file]
        all_office_plain = _all_office_for_plain_pdf(nodes)
        all_office_double = _all_office_for_double_pdf(nodes)

        def _export_local() -> None:
            d = QFileDialog.getExistingDirectory(w, "另存为", str(Path.home()))
            if not d:
                return
            out_dir = Path(d)
            n_ok = 0
            n_renamed = 0
            for n in sorted(nodes, key=lambda x: x.name.lower()):
                try:
                    data = ctx.vfs.read_file_bytes(n.id)
                except Exception as e:  # noqa: BLE001
                    QMessageBox.warning(w, "读取失败", f"{n.name}\n{e}")
                    continue
                safe_name = sanitize_windows_filename(n.name, fallback="未命名")
                if safe_name != n.name:
                    n_renamed += 1
                dest = unique_disk_path(out_dir, safe_name)
                try:
                    dest.write_bytes(data)
                except OSError as e:
                    QMessageBox.warning(w, "写入失败", f"{dest.name}\n{e}")
                    continue
                n_ok += 1
            summary = f"已保存 {n_ok} / {len(nodes)} 个文件到本机：\n{out_dir}"
            if n_renamed:
                summary += (
                    "\n\n部分文件名含有 Windows 不允许的字符（\\ / : * ? \" < > |），"
                    "已替换为下划线后再保存。"
                )
            QMessageBox.information(w, "另存为", summary)

        act_export = QAction(f"另存为… ({len(nodes)})", w)
        act_export.setIcon(Icons.save())
        act_export.setToolTip("将所选文件按原名（重名自动加序号）另存到所选的本机文件夹")
        act_export.triggered.connect(_export_local)  # type: ignore[arg-type]
        menu.addAction(act_export)

        if all_office_plain:
            def _to_pdf_vfs() -> None:
                batch_convert_docx_to_pdf_in_vfs(ctx, nodes, double_layer=False)

            act_pdf = QAction(f"转换为 PDF ({len(nodes)})", w)
            act_pdf.setIcon(Icons.file_pdf())
            act_pdf.setToolTip(
                "将所选 Word/Excel 依次转为 PDF，写入各文件所在目录；"
                "输出名为「源文件名.pdf」，冲突按「设置 → 文件名冲突」处理。"
            )
            act_pdf.triggered.connect(_to_pdf_vfs)  # type: ignore[arg-type]
            menu.addAction(act_pdf)

        if all_office_double:
            def _to_double_vfs() -> None:
                batch_convert_docx_to_pdf_in_vfs(ctx, nodes, double_layer=True)

            act_dbl = QAction(f"转换为双层 PDF ({len(nodes)})", w)
            act_dbl.setIcon(Icons.file_pdf())
            act_dbl.setToolTip(
                "将所选 Word/Excel 依次转为双层 PDF，写入各文件所在目录；"
                "输出名与冲突策略同「转换为 PDF」。"
            )
            act_dbl.triggered.connect(_to_double_vfs)  # type: ignore[arg-type]
            menu.addAction(act_dbl)
