"""Word 文档完整性校验 UI 流程（文件夹上下文菜单与导航面板共用）。"""

from __future__ import annotations

from PySide6.QtCore import Qt
from PySide6.QtWidgets import QApplication, QMessageBox, QProgressDialog

from fx.domain.vfs_node_extra import (
    DOCX_INTEGRITY_CORRUPT,
    DOCX_INTEGRITY_OK,
    FX_DOCX_INTEGRITY_KEY,
)
from fx.features.document_ops.infrastructure.docx_integrity import (
    DocxIntegrityTaskResult,
    collect_docx_files_in_subtree,
    is_docx_bytes_healthy,
)
from fx.core.vfs.service import VirtualFsService
from fx.ui.generation_task_center import GenerationTaskCenter
from fx.ui.host_shell import HostShell


def run_word_integrity_for_folder(
    host: HostShell,
    vfs: VirtualFsService,
    folder_id: str,
) -> None:
    """
    对指定文件夹子树执行 Word（.docx / .docm）完整性校验。

    宿主提供 ``start_docx_integrity_task`` / ``report_docx_integrity_progress`` /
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
    task_id = host.start_docx_integrity_task(folder_label=folder_label, total=total)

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

    for i, n in enumerate(nodes):
        dlg.setValue(i)
        path_txt = GenerationTaskCenter.vfs_node_display_path(vfs, n.id) or n.name
        dlg.setLabelText(path_txt)
        if dlg.wasCanceled():
            cancelled = True
            break
        host.report_docx_integrity_progress(task_id, i, total, path_txt)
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
        host.notify_file_decoration_refresh(n.id)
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
    host.complete_docx_integrity_task(task_id, result)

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
