"""
Word 批量生成任务中心：聚合各 :class:`~fx.ui.tabs.spreadsheet_tab.SpreadsheetTab` 触发的后台任务，
供 :class:`~fx.ui.tabs.generation_task_center_tab.GenerationTaskCenterTab` 展示。

设计对齐 py-tplx「任务中心」思路：状态栏负责瞬时进度，本模块保留可翻阅的历史与摘要。
"""

from __future__ import annotations

from datetime import datetime
from typing import Any

from PySide6.QtCore import QObject, Signal

from fx.domain.generation_tasks import BatchGenerationTaskRecord
from fx.services.docx_integrity import DocxIntegrityTaskResult
from fx.services.virtual_fs import ROOT_NODE_ID, VirtualFsService


class GenerationTaskCenter(QObject):
    """
    持有批量生成任务记录（内存、按工作空间会话）；超出上限时丢弃最旧条目。

    槽函数由 :class:`~fx.ui.signals.AppSignals` 上的 ``generation_task_*`` 信号驱动，
    与主窗口同线程，无需额外加锁。
    """

    changed = Signal()
    """任意记录增删改后发射，供任务中心 Tab 刷新表格。"""

    MAX_RECORDS = 100

    def __init__(self, parent: QObject | None = None) -> None:
        super().__init__(parent)
        self._order: list[str] = []
        self._by_id: dict[str, BatchGenerationTaskRecord] = {}

    def records_newest_first(self) -> list[BatchGenerationTaskRecord]:
        """按开始时间倒序（新任务在上）：与内部 ``_order`` 一致。"""
        return [self._by_id[tid] for tid in self._order if tid in self._by_id]

    def get_record(self, task_id: str) -> BatchGenerationTaskRecord | None:
        """按 ``task_id`` 取记录；供任务中心 Tab 定位或校验。"""
        return self._by_id.get(task_id)

    @staticmethod
    def vfs_node_display_path(vfs: VirtualFsService, node_id: str) -> str | None:
        """
        从工作空间根到该节点的展示路径（``文件夹 / … / 文件名``），与主表「输出路径」列风格一致。

        用于任务中心逐行结果中「成功」行的说明列，便于对照虚拟目录树。
        若节点已不存在则返回 ``None``，由调用方回退为其它展示文本。
        """
        parts: list[str] = []
        cur = vfs.get(node_id)
        if cur is None:
            return None
        while cur is not None:
            if cur.id != ROOT_NODE_ID:
                parts.append(cur.name)
            pid = cur.parent_id
            if not pid:
                break
            cur = vfs.get(pid)
        parts.reverse()
        return " / ".join(parts) if parts else None

    @staticmethod
    def _row_detail_output_node_ids(result: Any) -> list[str | None] | None:
        """
        将 ``BatchDocxBatchResult.created_node_ids``（仅成功行）按 ``row_details`` 顺序对齐为逐行列表。

        与 :meth:`BatchDocxGenerationService.run` 中先 ``append`` 成功节点再写 ``row_details`` 的语义一致。
        """
        rd = getattr(result, "row_details", None) or []
        if not rd:
            return None
        ids_iter = iter(list(getattr(result, "created_node_ids", []) or []))
        out: list[str | None] = []
        for _row_index, status, _detail in rd:
            if status == "成功":
                try:
                    out.append(next(ids_iter))
                except StopIteration:
                    out.append(None)
            else:
                out.append(None)
        return out

    def _enrich_row_detail_descriptions_with_paths(self, vfs: VirtualFsService, rec: BatchGenerationTaskRecord) -> None:
        """将逐行结果中「成功」行的说明替换为输出文件在工作区中的完整虚拟路径。"""
        rd = rec.row_details
        ids = rec.row_detail_output_node_ids
        if not rd or not ids or len(rd) != len(ids):
            return
        new_rows: list[tuple[int, str, str]] = []
        for (row_index0, status, detail), nid in zip(rd, ids, strict=True):
            if status == "成功" and isinstance(nid, str) and nid:
                disp = self.vfs_node_display_path(vfs, nid)
                new_rows.append((row_index0, status, disp if disp else detail))
            else:
                new_rows.append((row_index0, status, detail))
        rec.row_details = new_rows

    def _apply_output_path_fields(self, rec: BatchGenerationTaskRecord, result: Any) -> None:
        """根据批量结果中的 ``created_node_ids`` 填充输出路径与可打开节点 id。"""
        rec.output_anchor_node_id = None
        rec.output_display_path = "—"
        if result is None or not hasattr(result, "created_node_ids"):
            return
        ids = list(getattr(result, "created_node_ids", []) or [])
        if not ids:
            return
        nid = ids[0]
        host = self.parent()
        binding = getattr(host, "_binding", None)
        if binding is None:
            rec.output_anchor_node_id = nid
            rec.output_display_path = nid
            return
        vfs = binding.vfs()
        rec.output_anchor_node_id = nid
        disp = self.vfs_node_display_path(vfs, nid)
        rec.output_display_path = disp if disp else nid

    def on_task_started(
        self,
        task_id: str,
        title: str,
        data_source_name: str,
        total_rows: int,
    ) -> None:
        """登记新任务（通常与状态栏 ``start_task`` 同时）。"""
        now = datetime.now()
        rec = BatchGenerationTaskRecord(
            task_id=task_id,
            title=title,
            data_source_name=data_source_name,
            state="running",
            started_at=now,
            total_rows=max(0, total_rows),
            current=0,
            status_message="准备…",
            row_details=None,
            row_detail_output_node_ids=None,
        )
        if task_id in self._order:
            self._order.remove(task_id)
        self._by_id[task_id] = rec
        self._order.insert(0, task_id)
        self._trim()
        self.changed.emit()

    def on_task_progress(self, task_id: str, current: int, total: int, status_message: str) -> None:
        rec = self._by_id.get(task_id)
        if rec is None:
            return
        rec.current = max(0, current)
        rec.total_rows = max(rec.total_rows, max(0, total))
        rec.status_message = status_message
        self.changed.emit()

    def on_task_finished(self, task_id: str, result: Any) -> None:
        """
        ``result`` 为 :class:`~fx.services.batch_docx_generation.BatchDocxBatchResult`
        或 :class:`~fx.services.docx_integrity.DocxIntegrityTaskResult`。
        """
        if isinstance(result, DocxIntegrityTaskResult):
            self._finish_docx_integrity_task(task_id, result)
            return
        rec = self._by_id.get(task_id)
        if rec is None:
            return
        rec.state = "completed"
        rec.finished_at = datetime.now()
        if result is not None and hasattr(result, "success"):
            r = result
            s = int(getattr(r, "success", 0))
            sk = int(getattr(r, "skipped", 0))
            f = int(getattr(r, "failed", 0))
            rec.summary = f"成功 {s}，跳过 {sk}，失败 {f}"
            errs = getattr(r, "errors", None) or []
            if errs:
                # lines = [f"数据行 {i + 1}: {err}" for i, err in errs[:40]]
                lines = [f"数据行 {i + 1}无法继续生成文档，请修复或重建此文档后重试" for i, err in errs[:40]]
                more = "\n…" if len(errs) > 40 else ""
                rec.error_detail = "\n".join(lines) + more
            else:
                rec.error_detail = None
            rd = getattr(r, "row_details", None)
            rec.row_details = list(rd) if rd else []
            rec.row_detail_output_node_ids = self._row_detail_output_node_ids(r)
            host = self.parent()
            binding = getattr(host, "_binding", None)
            if binding is not None:
                self._enrich_row_detail_descriptions_with_paths(binding.vfs(), rec)
            if bool(getattr(r, "cancelled", False)):
                rec.summary = f"已取消 — {rec.summary}"
        else:
            rec.summary = "已完成"
            rec.row_details = []
            rec.row_detail_output_node_ids = None
        self._apply_output_path_fields(rec, result)
        self.changed.emit()

    def _finish_docx_integrity_task(self, task_id: str, result: DocxIntegrityTaskResult) -> None:
        rec = self._by_id.get(task_id)
        if rec is None:
            return
        rec.task_kind = "docx_integrity"
        rec.state = "completed"
        rec.finished_at = datetime.now()
        rec.data_source_name = result.folder_display_path or rec.data_source_name
        rec.summary = f"完好 {result.ok_count}，损坏或无法打开 {result.bad_count}"
        if result.cancelled:
            rec.summary = f"已取消 — {rec.summary}"
        rec.row_details = list(result.row_details)
        rec.row_detail_output_node_ids = list(result.row_detail_node_ids)
        rec.output_display_path = result.folder_display_path or "—"
        bad_lines = [f"{name} — {status}" for _idx, status, name in result.row_details]
        rec.error_detail = "\n".join(bad_lines[:200]) if bad_lines else None
        if len(bad_lines) > 200:
            rec.error_detail = (rec.error_detail or "") + "\n…"
        rec.output_anchor_node_id = None
        self.changed.emit()

    def on_task_failed(self, task_id: str, message: str) -> None:
        rec = self._by_id.get(task_id)
        if rec is None:
            return
        rec.state = "failed"
        rec.finished_at = datetime.now()
        rec.summary = "失败"
        rec.error_detail = message
        rec.status_message = message
        rec.row_details = None
        rec.row_detail_output_node_ids = None
        rec.output_anchor_node_id = None
        rec.output_display_path = "—"
        self.changed.emit()

    def clear_finished(self) -> None:
        """移除非运行中任务，释放列表。"""
        keep_running = [
            tid
            for tid in self._order
            if tid in self._by_id and self._by_id[tid].state == "running"
        ]
        for tid in list(self._by_id.keys()):
            if tid not in keep_running:
                self._by_id.pop(tid, None)
        self._order = [tid for tid in self._order if tid in self._by_id]
        self.changed.emit()

    def _trim(self) -> None:
        while len(self._order) > self.MAX_RECORDS:
            old = self._order.pop()
            self._by_id.pop(old, None)


__all__ = ["GenerationTaskCenter"]
