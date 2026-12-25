"""
文档动作提供者的公共部件：互斥任务槽、临时文件命名与「新文件已入库」通知。

只放被两个以上动作模块共用的能力，具体菜单项各自成模块，避免一个文件装下全部导出动作。
"""

from __future__ import annotations

from pathlib import Path
from fx.domain.windows_filename import sanitize_windows_filename
from fx.features.document_ops.application.api import (
    recover_after_docx_to_pdf_worker_abort,
)
from fx.presentation.adapters.qt_task_runtime import DOCX2PDF_SLOT, LAYER_PDF_SLOT, BackgroundTaskBoard
from fx.presentation.ports.host import HostShell


def install_document_export_tasks(board: BackgroundTaskBoard) -> None:
    """在主窗口的任务板上安装转 PDF 与双层 PDF 的互斥槽。取消时由槽自己停线程。"""
    board.install(
        DOCX2PDF_SLOT,
        cooperative_ms=20_000,
        terminate_wait_ms=5000,
        on_aborted=recover_after_docx_to_pdf_worker_abort,
        allow_terminate=False,
    )
    board.install(
        LAYER_PDF_SLOT,
        cooperative_ms=20_000,
        terminate_wait_ms=8000,
        allow_terminate=False,
    )


def emit_status(host: HostShell, text: str) -> None:
    """把动作进度发到状态栏（4 秒）。"""
    host.signals.status_message.emit(text, 4000)


def accepted_disk_name(name: str | None, *, fallback: str) -> str | None:
    """对话框确认后的文件名再规范一次，保证临时路径与写入工作区的名称都能落盘。"""
    if not name:
        return None
    return sanitize_windows_filename(name, fallback=fallback)


_OFFICE_PLAIN_PDF_SUFFIXES = (".docx", ".docm", ".xlsx", ".xls", ".xlsm")


_OFFICE_DOUBLE_PDF_SUFFIXES = _OFFICE_PLAIN_PDF_SUFFIXES


def is_office_plain_pdf_source(filename: str) -> bool:
    """判断文件名是否可转为普通 PDF（Word / Excel）。"""
    return filename.lower().endswith(_OFFICE_PLAIN_PDF_SUFFIXES)


def is_office_double_pdf_source(filename: str) -> bool:
    """判断文件名是否可作为 layer 双层 PDF 的源（Word / Excel）。"""
    return filename.lower().endswith(_OFFICE_DOUBLE_PDF_SUFFIXES)


def default_pdf_output_name(source_filename: str) -> str:
    """由源文件名推导可落盘的 PDF 名称（非法字符已替换，与单选对话框默认值一致）。"""
    stem = sanitize_windows_filename(Path(source_filename).stem, fallback="未命名")
    return f"{stem}.pdf"


def notify_vfs_file_created(host: HostShell, parent_id: str, file_id: str) -> None:
    """新文件已写入工作区：通知树与相关列表增量刷新。"""
    host.on_tree_node_created(parent_id, file_id)
