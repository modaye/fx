"""
树右键：单个 Word 导出普通 PDF 与 layer 双层 PDF。
"""

from __future__ import annotations

import shutil
import tempfile
import uuid
from pathlib import Path
from PySide6.QtGui import QAction
from PySide6.QtWidgets import QDialog, QMenu, QMessageBox
from fx.core.vfs.service import ROOT_NODE_ID
from fx.ui.action_registry import ActionContext, ActionProvider
from fx.presentation.adapters.qt_task_runtime import DOCX2PDF_SLOT, LAYER_PDF_SLOT, exclusive_slot
from fx.ui.dialogs.output_filename_dialog import OutputFilenameDialog
from fx.ui.icons import Icons
from fx.ui.system_open import write_temp_copy
from fx.features.document_ops.presentation.prefs import (
    read_file_conflict_strategy,
    read_layer_double_pdf_dpi,
)
from fx.features.document_ops.presentation.docx2pdf_worker import Docx2PdfWorker
from fx.ui.workers.layer_double_pdf_worker import LayerDoublePdfWorker

from fx.ui.document_actions.common import (
    accepted_disk_name,
    default_pdf_output_name,
    emit_status,
    is_office_double_pdf_source,
    is_office_plain_pdf_source,
    notify_vfs_file_created,
)


class ExportDocxPdfProvider(ActionProvider):
    """单选 Word/Excel：转为普通 PDF（后台 QThread + 状态栏任务，不阻塞主界面）。"""

    @property
    def priority(self) -> int:
        return 62

    def applies_to(self, ctx: ActionContext) -> bool:
        if len(ctx.selected_nodes) != 1:
            return False
        n = ctx.selected_nodes[0]
        return n.is_file and is_office_plain_pdf_source(n.name)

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

            default_name = default_pdf_output_name(n.name)
            dlg = OutputFilenameDialog(
                ctx.host,
                folder_display_name=folder_label,
                default_filename=default_name,
                suffix=".pdf",
                title="转换为PDF",
            )
            if dlg.exec() != QDialog.DialogCode.Accepted:
                return
            out_name = accepted_disk_name(dlg.normalized_filename(), fallback="未命名.pdf")
            if not out_name:
                return

            slot = exclusive_slot(ctx.host, DOCX2PDF_SLOT)
            if slot is None:
                QMessageBox.warning(ctx.host, "转换失败", "当前窗口不能托管后台转换任务。")
                return
            if slot.is_running():
                QMessageBox.information(
                    ctx.host,
                    "提示",
                    "已有 PDF 转换任务进行中，请等待完成后再试。",
                )
                return

            work_dir = Path(tempfile.mkdtemp(prefix="fx_pdf_"))
            source_temp = write_temp_copy(
                n.name,
                ctx.vfs.read_file_bytes(n.id),
                prefix="fx_docx2pdf_",
            )
            target_pdf = work_dir / out_name
            task_id = f"docx2pdf-{uuid.uuid4().hex[:10]}"
            sb = ctx.host.status_bar
            if sb is not None:
                sb.start_task(
                    task_id,
                    "转换为PDF",
                    total=0,
                    current=0,
                    status_text="排队…",
                )

            worker = Docx2PdfWorker(source_temp, target_pdf, parent=ctx.host)

            def _cleanup_files() -> None:
                shutil.rmtree(work_dir, ignore_errors=True)
                try:
                    source_temp.unlink(missing_ok=True)
                except OSError:
                    pass

            def on_progress(_cur: int, _total: int, msg: str) -> None:
                if sb is not None:
                    sb.update_task(task_id, status_text=msg)
                emit_status(ctx.host, msg)

            slot.occupy(
                task_id=task_id,
                worker=worker,
                cleanup=_cleanup_files,
                status_bar=sb,
                name="转换为 PDF",
            )

            def on_failed(msg: str) -> None:
                slot.release()
                if sb is not None:
                    sb.fail_task(task_id, msg)
                _cleanup_files()
                QMessageBox.warning(ctx.host, "转换失败", msg)

            def on_finished_ok(_pdf_path: str) -> None:
                cancelled = worker.is_cancel_requested()
                slot.release()
                if cancelled:
                    _cleanup_files()
                    return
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
                    emit_status(ctx.host, f"已转换 PDF：{out_name}")
                    notify_vfs_file_created(ctx.host, parent_id, dto.id)
                except Exception as e:  # noqa: BLE001
                    if sb is not None:
                        sb.fail_task(task_id, str(e))
                    QMessageBox.warning(ctx.host, "写入失败", str(e))
                finally:
                    _cleanup_files()

            worker.progress.connect(on_progress)
            worker.failed.connect(on_failed)
            worker.finished_ok.connect(on_finished_ok)
            worker.finished.connect(worker.deleteLater)
            worker.start()

        act.triggered.connect(_run)  # type: ignore[arg-type]
        menu.addAction(act)


class ExportDocxDoubleLayerPdfProvider(ActionProvider):
    """
    单选 Word/Excel：通过 ``layer`` 生成双层 PDF（图像层 + OCR 透明文本层）。

    依赖本机 Office 与 oar-ocr-json；耗时通常长于普通 docx2pdf。
    """

    @property
    def priority(self) -> int:
        # 高于普通「转换为PDF」，使相关菜单项相邻且双层选项更靠前
        return 63

    def applies_to(self, ctx: ActionContext) -> bool:
        if len(ctx.selected_nodes) != 1:
            return False
        n = ctx.selected_nodes[0]
        return n.is_file and is_office_double_pdf_source(n.name)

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

            default_name = default_pdf_output_name(n.name)
            dlg = OutputFilenameDialog(
                ctx.host,
                folder_display_name=folder_label,
                default_filename=default_name,
                suffix=".pdf",
                title="转换为双层 PDF",
            )
            if dlg.exec() != QDialog.DialogCode.Accepted:
                return
            out_name = accepted_disk_name(dlg.normalized_filename(), fallback="未命名.pdf")
            if not out_name:
                return

            slot = exclusive_slot(ctx.host, LAYER_PDF_SLOT)
            if slot is None:
                QMessageBox.warning(ctx.host, "转换失败", "当前窗口不能托管后台转换任务。")
                return
            if slot.is_running():
                QMessageBox.information(
                    ctx.host,
                    "提示",
                    "已有双层 PDF 转换任务进行中，请等待完成后再试。",
                )
                return

            work_dir = Path(tempfile.mkdtemp(prefix="fx_layerpdf_"))
            source_temp = write_temp_copy(
                n.name,
                ctx.vfs.read_file_bytes(n.id),
                prefix="fx_layer_double_",
            )
            target_pdf = work_dir / out_name
            task_id = f"layer-pdf-{uuid.uuid4().hex[:10]}"
            sb = ctx.host.status_bar
            if sb is not None:
                sb.start_task(
                    task_id,
                    "转换为双层 PDF（layer）",
                    total=0,
                    current=0,
                    status_text="排队…",
                )

            worker = LayerDoublePdfWorker(
                source_temp,
                target_pdf,
                dpi=read_layer_double_pdf_dpi(),
                parent=ctx.host,
            )

            def _cleanup_files() -> None:
                shutil.rmtree(work_dir, ignore_errors=True)
                try:
                    source_temp.unlink(missing_ok=True)
                except OSError:
                    pass

            slot.occupy(
                task_id=task_id,
                worker=worker,
                cleanup=_cleanup_files,
                status_bar=sb,
                name="双层 PDF",
            )

            def on_progress(cur: int, total: int, msg: str) -> None:
                if sb is not None:
                    sb.update_task(
                        task_id,
                        current=cur,
                        total=total,
                        status_text=msg,
                    )
                emit_status(ctx.host, msg)

            def on_failed(msg: str) -> None:
                slot.release()
                if sb is not None:
                    sb.fail_task(task_id, msg)
                _cleanup_files()
                QMessageBox.warning(ctx.host, "转换失败", msg)

            def on_finished_ok(_pdf_path: str) -> None:
                cancelled = worker.is_cancel_requested()
                slot.release()
                if cancelled:
                    _cleanup_files()
                    return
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
                        )
                    QMessageBox.information(ctx.host, "完成", f"已生成双层 PDF：{out_name}")
                    emit_status(ctx.host, f"已生成双层 PDF：{out_name}")
                    notify_vfs_file_created(ctx.host, parent_id, dto.id)
                except Exception as e:  # noqa: BLE001
                    if sb is not None:
                        sb.fail_task(task_id, str(e))
                    QMessageBox.warning(ctx.host, "写入失败", str(e))
                finally:
                    _cleanup_files()

            worker.progress.connect(on_progress)
            worker.failed.connect(on_failed)
            worker.finished_ok.connect(on_finished_ok)
            worker.finished.connect(worker.deleteLater)
            worker.start()

        act.triggered.connect(_run)  # type: ignore[arg-type]
        menu.addAction(act)
