"""跨组件使用的集中信号总线（对齐 py-tplx ``AppSignals`` 用法思路）。"""

from __future__ import annotations

from PySide6.QtCore import QObject, Signal


class AppSignals(QObject):
    """
    应用级 Qt 信号hub：由 :class:`~fx.ui.main_window.MainWindow` 持有并联入具体槽。

    新增横切能力时优先在此声明信号，避免控件间硬编码相互引用。
    """

    # —— UI / 工作区 ——
    status_message = Signal(str, int)
    """``message, timeout_ms``：超时 0 表示由状态栏默认处理。"""

    refresh_tree_requested = Signal()
    """请求重建整棵虚拟树（``invalidate_and_reset``）；仅用于 F5 / 显式「刷新树」等用户主动全量刷新。"""

    external_content_changed = Signal(str)
    """``node_id``：请打开中的预览从工作区重新读取这一节点。

    用于批量生成等「内容已在工作区、但不是外部程序保存」的刷新。
    外部程序保存由 :class:`~fx.presentation.adapters.qt_external_edit.ExternalEditService` 的
    ``committed`` 直接带上字节和代次，不要再转发到这个信号。
    """

    import_files_requested = Signal()
    """从欢迎页或工具栏触发：将文件导入当前目标目录（由宿主解析具体路径）。"""

    import_folder_requested = Signal()
    """导入文件夹到当前目标目录。"""

    import_data_requested = Signal()
    """导入数据源（Excel / CSV 等）到当前目标目录。"""

    import_workspace_backup_requested = Signal()
    """从备份包导入并注册工作空间。"""

    export_workspace_backup_requested = Signal()
    """将当前工作空间导出为备份包。"""

    word_integrity_requested = Signal()
    """对当前树选中文件夹（或根）子树执行 Word 文档完整性校验。"""

    word_to_pdf_local_requested = Signal()
    """对本机 Word / Excel 批量转 PDF（独立对话框）。"""

    word_to_double_pdf_local_requested = Signal()
    """对本机 Word / Excel 批量转双层 PDF（独立对话框）。"""

    excel_to_double_pdf_local_requested = Signal()
    """兼容旧信号：与 ``word_to_double_pdf_local_requested`` 同义。"""

    merge_docx_local_requested = Signal()
    """合并本机多个 Word 文档（独立对话框）。"""

    merge_pdf_local_requested = Signal()
    """合并本机多个 PDF（独立对话框）。"""

    cert_scan_local_requested = Signal()
    """选择本机文件夹，检查证件有效期。"""

    cert_info_local_requested = Signal()
    """选择本机文件夹，提取证件信息。"""

    # —— 批量 Word 生成任务中心（与状态栏任务进度并行）——
    generation_task_started = Signal(str, str, str, int)
    """``task_id, title, data_source_file_name, total_rows``"""

    generation_task_progress = Signal(str, int, int, str)
    """``task_id, current, total, status_text``"""

    generation_task_finished = Signal(str, object)
    """``task_id, batch_result``：``batch_result`` 为 :class:`~fx.features.batch_generation.infrastructure.batch_docx.service.BatchDocxBatchResult`。"""

    generation_task_failed = Signal(str, str)
    """``task_id, message``"""

    cancel_generation_task = Signal(str)
    """请求取消 ``task_id`` 对应的批量 Word 生成（由状态栏任务卡片触发）。"""

    # —— 预留（旧占位，可逐步废弃）——
    generation_started = Signal(int)
    generation_progress = Signal(int, int, int, str)
    generation_completed = Signal(int)
    generation_failed = Signal(int, str)


__all__ = ["AppSignals"]
