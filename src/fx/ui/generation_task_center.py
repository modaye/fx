"""
Word 批量生成任务中心：聚合各 :class:`~fx.ui.tabs.spreadsheet_tab.SpreadsheetTab` 触发的后台任务，
供 :class:`~fx.ui.tabs.generation_task_center_tab.GenerationTaskCenterTab` 展示。

设计对齐 py-tplx「任务中心」思路：状态栏负责瞬时进度，本模块保留可翻阅的历史与摘要。
"""

from __future__ import annotations

from collections.abc import Callable
from datetime import datetime
from typing import Any

from PySide6.QtCore import QObject, Signal
from loguru import logger

from fx.domain.generation_tasks import BatchGenerationTaskRecord
from fx.features.document_ops.infrastructure.docx_integrity import DocxIntegrityTaskResult
from fx.services.template_marker_validation import TemplateMarkerValidationResult
from fx.core.vfs.service import VirtualFsService
from fx.ui.local_output_reveal import collect_local_output_paths, primary_local_reveal_path


def _is_cert_info_result(result: Any) -> bool:
    """判断是否为证件信息提取结果。同样用类名，避免本模块强依赖 OCR 包。"""
    return type(result).__name__ == "CertInfoExtractResult"


def _is_cert_scan_result(result: Any) -> bool:
    """
    判断是否为证件扫描结果。

    用类名判断而非 ``isinstance``：``fx.features.certificates.domain.scan_result`` 会导入
    ``fx_certscan``，在模块顶层引入会让本模块在无 OCR 依赖的环境下也强依赖它。
    """
    return type(result).__name__ == "CertScanTaskResult"


class GenerationTaskCenter(QObject):
    """
    持有批量生成任务记录（内存、按工作空间会话）；超出上限时丢弃最旧条目。

    槽函数由 :class:`~fx.ui.signals.AppSignals` 上的 ``generation_task_*`` 信号驱动，
    与主窗口同线程，无需额外加锁。虚拟路径展示通过 ``vfs_provider`` 取得当前工作区，
    未打开工作空间时应返回 ``None``。
    """

    changed = Signal()
    """任意记录增删改后发射，供任务中心 Tab 刷新表格。"""

    MAX_RECORDS = 100

    def __init__(
        self,
        parent: QObject | None = None,
        *,
        vfs_provider: Callable[[], VirtualFsService | None] | None = None,
        repository: Any | None = None,
    ) -> None:
        """
        :param repository: 可选的
            :class:`~fx.persistence.task_records.TaskRecordRepository`。给出时记录会跨会话
            保留（工作空间 ``catalog.db``）；为 ``None`` 则只在本次会话内有效。
        """
        super().__init__(parent)
        self._vfs_provider = vfs_provider
        self._repository = repository
        self._order: list[str] = []
        self._by_id: dict[str, BatchGenerationTaskRecord] = {}
        if repository is not None:
            self._restore_from_repository()

    def _restore_from_repository(self) -> None:
        """启动时读回历史记录，让用户能继续找回上次生成的文档。"""
        repo = self._repository
        if repo is None:
            return
        try:
            repo.ensure_schema()
            records = repo.load_all(self.MAX_RECORDS)
        except Exception:  # noqa: BLE001
            logger.warning("恢复任务历史失败，本次以空历史启动", exc_info=True)
            return
        for rec in records:
            # 上次未正常退出时可能残留 running 状态，按失败收尾，避免永远显示进行中。
            if rec.state == "running":
                rec.state = "failed"
                rec.summary = rec.summary or "上次退出时任务未完成"
                rec.status_message = rec.status_message or "上次退出时任务未完成"
                try:
                    repo.save(rec)
                except Exception:  # noqa: BLE001
                    logger.warning("收尾残留任务状态失败: task_id={}", rec.task_id, exc_info=True)
            if rec.task_id in self._by_id:
                continue
            self._by_id[rec.task_id] = rec
            self._order.append(rec.task_id)
        self._order.sort(
            key=lambda tid: self._by_id[tid].started_at,
            reverse=True,
        )

    def attach_repository(self, repository: Any | None) -> None:
        """切换工作空间后重新绑定持久化仓库，并重建历史列表。"""
        self._repository = repository
        self._order.clear()
        self._by_id.clear()
        if repository is not None:
            self._restore_from_repository()
        self.changed.emit()

    def _persist(self, task_id: str) -> None:
        """把单条记录写入仓库；没有仓库或记录不存在时静默返回。"""
        repo = self._repository
        if repo is None:
            return
        rec = self._by_id.get(task_id)
        if rec is None:
            return
        try:
            repo.save(rec)
        except Exception:  # noqa: BLE001
            logger.warning("持久化任务记录失败: task_id={}", task_id, exc_info=True)

    def _persist_prune(self) -> None:
        """记录数超过上限时，同步删除数据库中的多余历史。"""
        repo = self._repository
        if repo is None:
            return
        try:
            repo.prune(set(self._order))
        except Exception:  # noqa: BLE001
            logger.warning("裁剪任务历史失败", exc_info=True)

    def _current_vfs(self) -> VirtualFsService | None:
        if self._vfs_provider is None:
            return None
        return self._vfs_provider()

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
        return vfs.node_display_path(node_id)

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
        vfs = self._current_vfs()
        if vfs is None:
            rec.output_anchor_node_id = nid
            rec.output_display_path = nid
            return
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
        self._persist(task_id)
        self._persist_prune()
        self.changed.emit()

    def on_task_progress(self, task_id: str, current: int, total: int, status_message: str) -> None:
        rec = self._by_id.get(task_id)
        if rec is None:
            return
        rec.current = max(0, current)
        rec.total_rows = max(rec.total_rows, max(0, total))
        rec.status_message = status_message
        # 进度更新非常频繁，不逐次落盘；任务结束时会统一写入完整结果。
        self.changed.emit()

    def on_task_finished(self, task_id: str, result: Any) -> None:
        """
        ``result`` 为批量生成结果、Word 校验结果、模板标记校验结果或证件扫描结果。
        """
        if isinstance(result, DocxIntegrityTaskResult):
            self._finish_docx_integrity_task(task_id, result)
            return
        if isinstance(result, TemplateMarkerValidationResult):
            self._finish_template_marker_validation_task(task_id, result)
            return
        if _is_cert_info_result(result):
            self._finish_cert_info_extract_task(task_id, result)
            return
        if _is_cert_scan_result(result):
            self._finish_cert_scan_task(task_id, result)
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
            vfs = self._current_vfs()
            if vfs is not None:
                self._enrich_row_detail_descriptions_with_paths(vfs, rec)
            if bool(getattr(r, "cancelled", False)):
                rec.summary = f"已取消 — {rec.summary}"
        else:
            rec.summary = "已完成"
            rec.row_details = []
            rec.row_detail_output_node_ids = None
        self._apply_output_path_fields(rec, result)
        self._persist(task_id)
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
        self._persist(task_id)
        self.changed.emit()

    def _finish_template_marker_validation_task(
        self,
        task_id: str,
        result: TemplateMarkerValidationResult,
    ) -> None:
        """写入模板 Jinja 标记校验的逐行结果。"""
        rec = self._by_id.get(task_id)
        if rec is None:
            return
        rec.task_kind = "template_marker_validate"
        rec.state = "completed"
        rec.finished_at = datetime.now()
        if result.data_source_name:
            rec.data_source_name = result.data_source_name
        rec.summary = f"通过 {result.ok_count}，不匹配或失败 {result.bad_count}"
        if result.cancelled:
            rec.summary = f"已取消 — {rec.summary}"
        rec.row_details = list(result.row_details)
        rec.row_detail_output_node_ids = [None] * len(result.row_details)
        rec.output_display_path = "—"
        rec.output_anchor_node_id = None
        if result.errors:
            blocks: list[str] = []
            for i, err in result.errors[:80]:
                blocks.append(f"【数据行 {i + 1}】\n{err}")
            more = "\n\n…" if len(result.errors) > 80 else ""
            rec.error_detail = "\n\n".join(blocks) + more
        else:
            rec.error_detail = None
        self._persist(task_id)
        self.changed.emit()

    def _finish_cert_scan_task(self, task_id: str, result: Any) -> None:
        """写入证件有效期扫描的逐条结果。"""
        rec = self._by_id.get(task_id)
        if rec is None:
            return
        rec.task_kind = "cert_scan"
        rec.state = "completed"
        rec.finished_at = datetime.now()
        rec.summary = result.summary_text()
        rec.total_rows = int(getattr(result, "total", 0))
        rec.current = int(getattr(result, "processed", 0))
        rec.row_details = list(getattr(result, "row_details", []) or [])
        # 证件扫描的每个明细行都对应一个 VFS 文件节点（图片或含图的 Word 文档），
        # 任务中心据此支持点击定位
        node_ids = list(getattr(result, "row_detail_node_ids", []) or [])
        if len(node_ids) != len(rec.row_details):
            node_ids = [None] * len(rec.row_details)
        rec.row_detail_output_node_ids = node_ids
        local_paths = collect_local_output_paths(result)
        rec.output_local_paths = local_paths or None
        rec.output_display_path = getattr(result, "report_display_path", "") or "—"
        rec.output_anchor_node_id = getattr(result, "report_node_id", "") or None
        if local_paths and (not rec.output_display_path or rec.output_display_path == "—"):
            target = primary_local_reveal_path(local_paths)
            rec.output_display_path = str(target) if target is not None else local_paths[0]
        report_tip = getattr(result, "report_display_path", "")
        rec.error_detail = f"报告文件：{report_tip}" if report_tip else None
        # 扫描范围（是否含 Word 内嵌图片）写进状态说明，避免用户误以为漏扫了 Word
        scope_tip = ""
        scope_text = getattr(result, "scope_text", None)
        if callable(scope_text):
            try:
                scope_tip = str(scope_text())
            except Exception:  # noqa: BLE001
                scope_tip = ""
        rec.status_message = scope_tip or rec.status_message
        self._persist(task_id)
        self.changed.emit()

    def _finish_cert_info_extract_task(self, task_id: str, result: Any) -> None:
        """写入证件信息提取的逐条结果，并记下本机信息表路径以便在资源管理器中选中。"""
        rec = self._by_id.get(task_id)
        if rec is None:
            return
        rec.task_kind = "cert_info_extract"
        rec.state = "completed"
        rec.finished_at = datetime.now()
        rec.summary = result.summary_text()
        rec.total_rows = int(getattr(result, "total", 0))
        rec.current = int(getattr(result, "processed", 0))
        rec.row_details = list(getattr(result, "row_details", []) or [])
        node_ids = list(getattr(result, "row_detail_node_ids", []) or [])
        if len(node_ids) != len(rec.row_details):
            node_ids = [None] * len(rec.row_details)
        rec.row_detail_output_node_ids = node_ids
        local_paths = collect_local_output_paths(result)
        rec.output_local_paths = local_paths or None
        files = list(getattr(result, "info_files", []) or [])
        anchor = next((str(getattr(item, "node_id", "") or "") for item in files if getattr(item, "node_id", "")), "")
        rec.output_anchor_node_id = anchor or None
        location = str(getattr(result, "output_location", "") or "").strip()
        if local_paths:
            target = primary_local_reveal_path(local_paths)
            rec.output_display_path = str(target) if target is not None else local_paths[0]
        elif location:
            rec.output_display_path = location
        elif files:
            rec.output_display_path = str(getattr(files[0], "file_name", "") or "—")
        else:
            rec.output_display_path = "—"
        scope_text = getattr(result, "scope_text", None)
        if callable(scope_text):
            try:
                rec.status_message = str(scope_text()) or rec.status_message
            except Exception:  # noqa: BLE001
                pass
        self._persist(task_id)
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
        rec.output_local_paths = None
        self._persist(task_id)
        self.changed.emit()

    def clear_finished(self) -> None:
        """移除非运行中任务，释放列表，并同步清理持久化历史。"""
        keep_running = [
            tid
            for tid in self._order
            if tid in self._by_id and self._by_id[tid].state == "running"
        ]
        for tid in list(self._by_id.keys()):
            if tid not in keep_running:
                self._by_id.pop(tid, None)
        self._order = [tid for tid in self._order if tid in self._by_id]
        repo = self._repository
        if repo is not None:
            try:
                repo.clear_finished()
            except Exception:  # noqa: BLE001
                logger.warning("清除已结束任务历史失败", exc_info=True)
        self.changed.emit()

    def _trim(self) -> None:
        while len(self._order) > self.MAX_RECORDS:
            old = self._order.pop()
            self._by_id.pop(old, None)


__all__ = ["GenerationTaskCenter"]
