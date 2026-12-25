"""Word 文件校验任务的状态栏与任务中心上报。

校验流程只关心「查到第几个文件」；任务号登记、汇总文案换算、把开始/进度/结束广播到信号总线
这些装配动作集中在本模块，由主窗口按 :class:`~fx.ui.host_shell.HostShell` 契约转出。
"""

from __future__ import annotations

import uuid

from fx.features.document_ops.infrastructure.docx_integrity import DocxIntegrityTaskResult
from fx.ui.components.status_bar import AppStatusBar
from fx.ui.generation_task_center import GenerationTaskCenter
from fx.ui.signals import AppSignals

__all__ = ["DocxIntegrityProgress"]

_TASK_LABEL = "Word 文件校验"
_RECORD_KIND = "docx_integrity"


class DocxIntegrityProgress:
    """把一次校验映射成状态栏任务与任务中心记录。"""

    def __init__(
        self,
        *,
        status_bar: AppStatusBar,
        signals: AppSignals,
        task_center: GenerationTaskCenter,
    ) -> None:
        self._status_bar = status_bar
        self._signals = signals
        self._task_center = task_center

    def start(self, *, folder_label: str, total: int) -> str:
        """登记校验任务（状态栏 + 任务中心）并返回任务号。"""
        task_id = str(uuid.uuid4())
        self._status_bar.start_task(task_id, _TASK_LABEL, total=total, current=0, status_text="准备…")
        self._signals.generation_task_started.emit(task_id, _TASK_LABEL, folder_label, total)
        rec = self._task_center.get_record(task_id)
        if rec is not None:
            rec.task_kind = _RECORD_KIND
        return task_id

    def report(self, task_id: str, current: int, total: int, message: str) -> None:
        """更新进度（当前文件路径显示在状态栏与任务记录中）。"""
        self._status_bar.update_task(task_id, current=current, total=total, status_text=message)
        self._signals.generation_task_progress.emit(task_id, current, total, message)

    def complete(self, task_id: str, result: DocxIntegrityTaskResult) -> None:
        """结束校验：写状态栏汇总并广播结果（任务中心据此打开逐文件明细）。"""
        summary = f"完好 {result.ok_count}，损坏或无法打开 {result.bad_count}"
        if result.cancelled:
            summary = f"已取消 — {summary}"
        self._status_bar.finish_task(
            task_id, status_text=summary, current=result.processed, total=result.total
        )
        self._signals.generation_task_finished.emit(task_id, result)
