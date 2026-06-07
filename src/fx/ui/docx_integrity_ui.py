"""Word 文档完整性校验 UI 流程（文件夹上下文菜单与导航面板共用）。"""

from __future__ import annotations

import uuid
from typing import Any

from PySide6.QtCore import Qt
from PySide6.QtWidgets import QApplication, QMessageBox, QProgressDialog, QWidget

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
from fx.services.virtual_fs import VirtualFsService
from fx.ui.generation_task_center import GenerationTaskCenter


def _notify_file_decoration_refresh(host: Any, node_id: str) -> None:
    """目录树与已打开的文件夹浏览 Tab 同步刷新节点图标（如 Word 校验状态）。"""
    notify = getattr(host, "notify_file_decoration_refresh", None)
    if callable(notify):
        notify(node_id)
        return
    m = getattr(host, "_model", None)
    if m is not None and hasattr(m, "notify_file_content_synced"):
        m.notify_file_content_synced(node_id)  # type: ignore[attr-defined]


def run_word_integrity_for_folder(
    host: QWidget,
    vfs: VirtualFsService,
    folder_id: str,
) -> None:
    """
    对指定文件夹子树执行 Word（.docx / .docm）完整性校验。

    依赖宿主提供 ``start_docx_integrity_task`` / ``report_docx_integrity_progress`` /
    ``complete_docx_integrity_task``（通常为 :class:`~fx.ui.main_window.MainWindow`）。
    """
    nodes = collect_docx_files_in_subtree(vfs, folder_id)
    folder = vfs.get(folder_id)
    if not nodes:
        QMessageBox.information(host, "Word 文件校验", "当前文件夹子树中没有 .docx / .docm 文件。")
        return

    folder_label = GenerationTaskCenter.vfs_node_display_path(vfs, folder_id) or (
        folder.name if folder is not None else folder_id
    )
    total = len(nodes)
    start_fn = getattr(host, "start_docx_integrity_task", None)
    if callable(start_fn):
        task_id = start_fn(folder_label=folder_label, total=total)
    else:
        task_id = str(uuid.uuid4())

    dlg = QProgressDialog("正在校验 Word 文档…", "取消", 0, total, host)
    dlg.setWindowTitle("Word 文件校验")
    dlg.setWindowModality(Qt.WindowModality.WindowModal)
    dlg.setMinimumDuration(0)

    ok_n = 0
    bad_n = 0
    processed = 0
    row_details: list[tuple[int, str, str]] = []
    row_node_ids: list[str | None] = []
    cancelled = False
    report_progress = getattr(host, "report_docx_integrity_progress", None)

    for i, n in enumerate(nodes):
        dlg.setValue(i)
        path_txt = GenerationTaskCenter.vfs_node_display_path(vfs, n.id) or n.name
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
            data = vfs.read_file_bytes(n.id)
            healthy = is_docx_bytes_healthy(data)
        except Exception:  # noqa: BLE001
            healthy = False
            status = "无法读取"

        if healthy:
            vfs.merge_node_extra(n.id, {FX_DOCX_INTEGRITY_KEY: DOCX_INTEGRITY_OK})
            ok_n += 1
            status = "完好"
        else:
            vfs.merge_node_extra(n.id, {FX_DOCX_INTEGRITY_KEY: DOCX_INTEGRITY_CORRUPT})
            bad_n += 1
        _notify_file_decoration_refresh(host, n.id)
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
    complete_fn = getattr(host, "complete_docx_integrity_task", None)
    if callable(complete_fn):
        complete_fn(task_id, result)
    else:
        center = getattr(host, "_generation_task_center", None)
        if center is not None and isinstance(center, GenerationTaskCenter):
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
    QMessageBox.information(host, "Word 文件校验", summary)


__all__ = ["run_word_integrity_for_folder"]
