"""Word 批量生成任务中心 Tab：筛选任务列表、逐行结果与错误详情。"""

from __future__ import annotations

from pathlib import Path

from PySide6.QtCore import Qt
from PySide6.QtGui import QColor, QGuiApplication
from PySide6.QtWidgets import (
    QAbstractItemView,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QLineEdit,
    QMessageBox,
    QPushButton,
    QSplitter,
    QTableWidget,
    QTableWidgetItem,
    QVBoxLayout,
    QWidget,
)

from fx.domain.generation_tasks import BatchGenerationTaskRecord
from fx.ui.dialogs.copyable_text_result_dialog import CopyableTextResultDialog
from fx.ui.generation_task_center import GenerationTaskCenter
from fx.presentation.ports.host import HostShell
from fx.ui.local_output_reveal import primary_local_reveal_path
from fx.ui.shell_reveal import reveal_file_in_os_file_manager


class GenerationTaskCenterTab(QWidget):
    """
    展示 :class:`~fx.ui.generation_task_center.GenerationTaskCenter` 中的记录；
    支持关键字筛选、主表选中后下方展示逐行状态；与状态栏任务按钮互补。
    """

    def __init__(
        self,
        center: GenerationTaskCenter,
        host: HostShell,
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self._center = center
        self._host = host
        self._visible_recs: list[BatchGenerationTaskRecord] = []

        layout = QVBoxLayout(self)
        layout.setContentsMargins(8, 8, 8, 8)
        layout.setSpacing(8)

        row = QHBoxLayout()
        self._btn_clear = QPushButton("清除已结束任务", self)
        self._btn_clear.clicked.connect(self._on_clear_finished)
        row.addWidget(self._btn_clear)
        row.addStretch()
        layout.addLayout(row)

        filter_row = QHBoxLayout()
        filter_row.addWidget(QLabel("筛选：", self))
        self._filter_edit = QLineEdit(self)
        self._filter_edit.setPlaceholderText(
            "输入关键字，匹配时间 / 数据源 / 标题 / 任务 ID / 输出路径 / 说明 / 状态…"
        )
        self._filter_edit.textChanged.connect(self._apply_filter)
        filter_row.addWidget(self._filter_edit, stretch=1)
        layout.addLayout(filter_row)

        splitter = QSplitter(Qt.Orientation.Vertical, self)
        splitter.setChildrenCollapsible(False)

        self._table = QTableWidget(splitter)
        self._table.setColumnCount(7)
        self._table.setHorizontalHeaderLabels(
            ["开始时间", "数据源", "任务", "状态", "进度", "输出路径", "说明"],
        )
        self._table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self._table.setSelectionMode(QAbstractItemView.SelectionMode.SingleSelection)
        self._table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self._table.verticalHeader().setVisible(False)
        hdr = self._table.horizontalHeader()
        hdr.setStretchLastSection(False)
        for c in range(self._table.columnCount()):
            hdr.setSectionResizeMode(c, QHeaderView.ResizeMode.Interactive)
        self._table.doubleClicked.connect(self._on_double_click)
        self._table.cellClicked.connect(self._on_main_cell_clicked)
        self._table.itemSelectionChanged.connect(self._on_main_selection_changed)

        detail_wrap = QWidget(splitter)
        dv = QVBoxLayout(detail_wrap)
        dv.setContentsMargins(0, 4, 0, 0)
        dv.setSpacing(4)

        caption_row = QHBoxLayout()
        self._detail_caption = QLabel("逐行结果：", detail_wrap)
        caption_row.addWidget(self._detail_caption, stretch=1)
        self._btn_copy_detail = QPushButton("复制结果", detail_wrap)
        self._btn_copy_detail.setToolTip("将当前任务的摘要与逐行明细复制到剪贴板")
        self._btn_copy_detail.clicked.connect(self._on_copy_detail)
        caption_row.addWidget(self._btn_copy_detail)
        self._btn_open_detail = QPushButton("打开详情", detail_wrap)
        self._btn_open_detail.setToolTip("打开可滚动、可复制的完整文本详情")
        self._btn_open_detail.clicked.connect(self._on_open_detail_dialog)
        caption_row.addWidget(self._btn_open_detail)
        dv.addLayout(caption_row)

        self._detail_empty_hint = QLabel("", detail_wrap)
        self._detail_empty_hint.setWordWrap(True)
        self._detail_empty_hint.setProperty("secondary", True)
        self._detail_empty_hint.setVisible(False)
        dv.addWidget(self._detail_empty_hint)

        self._detail_table = QTableWidget(detail_wrap)
        self._detail_table.setColumnCount(3)
        self._detail_table.setHorizontalHeaderLabels(["数据行", "状态", "说明"])
        self._detail_table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self._detail_table.setSelectionMode(QAbstractItemView.SelectionMode.ExtendedSelection)
        self._detail_table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self._detail_table.setWordWrap(True)
        self._detail_table.setTextElideMode(Qt.TextElideMode.ElideNone)
        self._detail_table.verticalHeader().setVisible(False)
        self._detail_table.verticalHeader().setSectionResizeMode(QHeaderView.ResizeMode.ResizeToContents)
        dh = self._detail_table.horizontalHeader()
        dh.setSectionResizeMode(0, QHeaderView.ResizeMode.ResizeToContents)
        dh.setSectionResizeMode(1, QHeaderView.ResizeMode.ResizeToContents)
        dh.setSectionResizeMode(2, QHeaderView.ResizeMode.Stretch)
        self._detail_table.cellClicked.connect(self._on_detail_cell_clicked)
        dv.addWidget(self._detail_table)

        splitter.addWidget(self._table)
        splitter.addWidget(detail_wrap)
        splitter.setStretchFactor(0, 2)
        splitter.setStretchFactor(1, 3)
        splitter.setSizes([280, 320])
        layout.addWidget(splitter)

        self._center.changed.connect(self._reload)
        self._reload()

    def focus_task_by_id(self, task_id: str) -> None:
        """
        在列表中选中并滚动到指定任务；若当前筛选隐藏了该行则清空筛选后重试。

        供主窗口在批量生成结束或失败后自动打开本 Tab 时调用。
        """
        self._filter_edit.blockSignals(True)
        self._filter_edit.clear()
        self._filter_edit.blockSignals(False)
        self._apply_filter()
        self._select_task_row(task_id)

    def _select_task_row(self, task_id: str) -> None:
        for row in range(self._table.rowCount()):
            it0 = self._table.item(row, 0)
            if it0 is None:
                continue
            tid = it0.data(Qt.ItemDataRole.UserRole)
            if tid == task_id:
                self._table.selectRow(row)
                idx = self._table.model().index(row, 0)
                self._table.scrollTo(idx, QAbstractItemView.ScrollHint.PositionAtCenter)
                return

    def _reload(self) -> None:
        self._apply_filter()

    def _apply_filter(self) -> None:
        needle = self._filter_edit.text().strip().lower()
        all_recs = self._center.records_newest_first()
        if needle:
            self._visible_recs = [r for r in all_recs if self._record_matches_filter(r, needle)]
        else:
            self._visible_recs = list(all_recs)

        prev_id: str | None = None
        cur = self._table.currentRow()
        if 0 <= cur < self._table.rowCount():
            it = self._table.item(cur, 0)
            if it is not None:
                x = it.data(Qt.ItemDataRole.UserRole)
                if isinstance(x, str):
                    prev_id = x

        self._table.setRowCount(len(self._visible_recs))
        for r, rec in enumerate(self._visible_recs):
            self._set_main_row(r, rec)

        if prev_id:
            for row in range(self._table.rowCount()):
                it0 = self._table.item(row, 0)
                if it0 is not None and it0.data(Qt.ItemDataRole.UserRole) == prev_id:
                    self._table.selectRow(row)
                    break
        elif self._table.rowCount() > 0:
            self._table.selectRow(0)
        self._resize_main_columns_to_contents()
        self._refresh_detail_table()

    def _resize_main_columns_to_contents(self) -> None:
        """初次填充后按内容估宽，列模式仍为 Interactive 以便用户拖动调整。"""
        self._table.resizeColumnsToContents()

    @staticmethod
    def _record_matches_filter(rec: BatchGenerationTaskRecord, needle: str) -> bool:
        st_zh = {"running": "进行中", "completed": "已完成", "failed": "失败"}.get(rec.state, rec.state)
        parts = [
            rec.task_id,
            rec.title,
            rec.data_source_name,
            rec.summary,
            rec.output_display_path,
            rec.status_message,
            rec.started_at.strftime("%Y-%m-%d %H:%M:%S"),
            rec.state,
            st_zh,
            rec.error_detail or "",
        ]
        return needle in "\n".join(parts).lower()

    def _current_record(self) -> BatchGenerationTaskRecord | None:
        row = self._table.currentRow()
        if row < 0 or row >= len(self._visible_recs):
            return None
        return self._visible_recs[row]

    def _on_main_cell_clicked(self, row: int, column: int) -> None:
        """单击「输出路径」时，在资源管理器或目录树中选中生成结果。"""
        if column != 5 or row < 0 or row >= len(self._visible_recs):
            return
        self._reveal_record_output(self._visible_recs[row])

    def _on_detail_cell_clicked(self, row: int, _col: int) -> None:
        """
        单击明细。

        本机结果文件在资源管理器中选中；工作区文件仍在目录树中定位，不打开预览。
        """
        rec = self._current_record()
        if rec is None:
            return
        paths = self._result_paths(rec)
        if row < len(paths):
            reveal_file_in_os_file_manager(Path(paths[row]))
            return
        nid = self._detail_node_id_at_visible_row(rec, row - len(paths))
        if not nid:
            return
        self._host.reveal_tree_node(nid, open_node=False)

    def _reveal_record_output(self, rec: BatchGenerationTaskRecord) -> bool:
        """选中这条任务的生成结果。本机文件走资源管理器，工作区文件走目录树。"""
        paths = self._result_paths(rec)
        if not paths:
            display = (rec.output_display_path or "").strip()
            if display and display != "—":
                candidate = Path(display)
                if candidate.is_absolute():
                    paths = [display]
        target = primary_local_reveal_path(paths)
        if target is not None:
            reveal_file_in_os_file_manager(target)
            return True
        if rec.output_anchor_node_id:
            self._host.reveal_tree_node(rec.output_anchor_node_id, open_node=False)
            return True
        return False

    @staticmethod
    def _result_paths(rec: BatchGenerationTaskRecord) -> list[str]:
        """证件检查和信息提取写到本机的结果文件。其它任务没有这份路径。"""
        if rec.task_kind not in {"cert_scan", "cert_info_extract"}:
            return []
        return [path for path in (rec.output_local_paths or []) if str(path).strip()]

    def _detail_node_id_at_visible_row(self, rec: BatchGenerationTaskRecord, visible_row: int) -> str | None:
        rows = self._filtered_row_details(rec)
        ids = self._filtered_row_node_ids(rec)
        if visible_row < 0 or visible_row >= len(rows) or visible_row >= len(ids):
            return None
        nid = ids[visible_row]
        if rec.task_kind in {"docx_integrity", "cert_scan", "cert_info_extract"}:
            # 这几类任务的每行都直接对应一个文件；本机结果行在前面单独处理
            return nid if isinstance(nid, str) and nid else None
        if rows[visible_row][1] != "成功":
            return None
        return nid if isinstance(nid, str) and nid else None

    def _filtered_row_details(self, rec: BatchGenerationTaskRecord) -> list[tuple[int, str, str]]:
        return list(rec.row_details or [])

    def _filtered_row_node_ids(self, rec: BatchGenerationTaskRecord) -> list[str | None]:
        rd = rec.row_details or []
        ids = rec.row_detail_output_node_ids or []
        if len(ids) != len(rd):
            return [None] * len(rd)
        return list(ids)

    def _set_main_row(self, row: int, rec: BatchGenerationTaskRecord) -> None:
        t0 = rec.started_at.strftime("%Y-%m-%d %H:%M:%S")

        def item(text: str) -> QTableWidgetItem:
            it = QTableWidgetItem(text)
            it.setFlags(it.flags() & ~Qt.ItemFlag.ItemIsEditable)
            return it

        prog = ""
        if rec.total_rows > 0:
            prog = f"{min(rec.current, rec.total_rows)}/{rec.total_rows}"
        elif rec.state == "running":
            prog = "—"

        it0 = item(t0)
        it0.setData(Qt.ItemDataRole.UserRole, rec.task_id)
        self._table.setItem(row, 0, it0)
        self._table.setItem(row, 1, item(rec.data_source_name))
        self._table.setItem(row, 2, item(rec.title))
        st = {"running": "进行中", "completed": "已完成", "failed": "失败"}.get(
            rec.state,
            rec.state,
        )
        self._table.setItem(row, 3, item(st))
        self._table.setItem(row, 4, item(prog))
        path_txt = rec.output_display_path or "—"
        path_it = item(path_txt)
        if self._result_paths(rec) or rec.output_anchor_node_id:
            path_it.setToolTip("单击在文件资源管理器或目录树中选中该结果")
        self._table.setItem(row, 5, path_it)
        if rec.state == "running":
            detail_txt = rec.status_message
        elif rec.state == "failed":
            detail_txt = (rec.status_message or rec.summary).strip()
        else:
            detail_txt = rec.summary
        if len(detail_txt) > 200:
            detail_txt = detail_txt[:200] + "…"
        self._table.setItem(row, 6, item(detail_txt))

    def _on_main_selection_changed(self) -> None:
        self._refresh_detail_table()

    def _refresh_detail_table(self) -> None:
        rec = self._current_record()
        if rec is None:
            self._detail_table.setRowCount(0)
            self._detail_empty_hint.setVisible(False)
            self._btn_copy_detail.setEnabled(False)
            self._btn_open_detail.setEnabled(False)
            return
        self._btn_copy_detail.setEnabled(True)
        self._btn_open_detail.setEnabled(True)

        is_integrity = rec.task_kind == "docx_integrity"
        is_marker = rec.task_kind == "template_marker_validate"
        is_cert = rec.task_kind == "cert_scan"
        is_info = rec.task_kind == "cert_info_extract"
        result_paths = self._result_paths(rec)
        if is_integrity:
            self._detail_caption.setText("异常 Word 文件：")
            self._detail_table.setHorizontalHeaderLabels(["序号", "状态", "完整路径"])
        elif is_marker:
            self._detail_caption.setText("模板标记校验（与数据表行号一致，从 1 起计）：")
            self._detail_table.setHorizontalHeaderLabels(["数据行", "状态", "说明"])
        elif is_cert:
            self._detail_caption.setText("需处理的证件（含判定依据）。结果文件可单击，在资源管理器中选中：")
            self._detail_table.setHorizontalHeaderLabels(["序号", "状态", "文件与依据"])
        elif is_info:
            self._detail_caption.setText("提取结果与需核对的材料。结果文件可单击，在资源管理器中选中：")
            self._detail_table.setHorizontalHeaderLabels(["序号", "状态", "文件与依据"])
        else:
            self._detail_caption.setText("逐行结果（与数据表行号一致，从 1 起计）：")
            self._detail_table.setHorizontalHeaderLabels(["数据行", "状态", "说明"])

        rd = self._filtered_row_details(rec)
        if is_integrity and not rd and not result_paths:
            self._detail_table.setRowCount(0)
            self._detail_empty_hint.setText("本次校验未发现损坏或无法读取的文件。")
            self._detail_empty_hint.setVisible(True)
            return
        self._detail_empty_hint.setVisible(False)
        if not rd and not result_paths:
            self._detail_table.setRowCount(0)
            return

        def ditem(text: str, *, bad: bool = False) -> QTableWidgetItem:
            it = QTableWidgetItem(text)
            it.setFlags(it.flags() & ~Qt.ItemFlag.ItemIsEditable)
            it.setTextAlignment(Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignTop)
            if bad:
                it.setForeground(QColor("#c62828"))
            return it

        self._detail_table.setRowCount(len(result_paths) + len(rd))
        for i, path in enumerate(result_paths):
            path_item = ditem(path)
            path_item.setToolTip("单击在文件资源管理器中选中该文件")
            self._detail_table.setItem(i, 0, ditem("—"))
            self._detail_table.setItem(i, 1, ditem("结果文件"))
            self._detail_table.setItem(i, 2, path_item)
        for i, (row_index0, status, detail) in enumerate(rd, start=len(result_paths)):
            if is_integrity:
                bad = True
            elif is_marker:
                bad = status not in {"通过"}
            elif is_cert:
                bad = status in {"已过期", "即将过期", "不合格", "待核对"}
            else:
                bad = status not in {"成功", "跳过"}
            self._detail_table.setItem(i, 0, ditem(str(row_index0 + 1), bad=bad))
            self._detail_table.setItem(i, 1, ditem(status, bad=bad))
            self._detail_table.setItem(i, 2, ditem(detail, bad=bad))
        self._detail_table.resizeRowsToContents()

    @staticmethod
    def _format_record_report(rec: BatchGenerationTaskRecord) -> tuple[str, str]:
        """返回 ``(摘要, 正文)``，供复制与详情对话框共用。"""
        st = {"running": "进行中", "completed": "已完成", "failed": "失败"}.get(rec.state, rec.state)
        summary = (rec.summary or rec.status_message or st).strip() or st
        lines: list[str] = [
            f"任务：{rec.title}",
            f"数据源：{rec.data_source_name or '—'}",
            f"状态：{st}",
            f"摘要：{summary}",
            f"开始：{rec.started_at.strftime('%Y-%m-%d %H:%M:%S')}",
        ]
        if rec.finished_at is not None:
            lines.append(f"结束：{rec.finished_at.strftime('%Y-%m-%d %H:%M:%S')}")
        if rec.output_display_path and rec.output_display_path != "—":
            lines.append(f"输出路径：{rec.output_display_path}")
        lines.append("")

        if rec.error_detail:
            lines.append("—— 问题汇总 ——")
            lines.append(rec.error_detail.rstrip())
            lines.append("")

        rd = list(rec.row_details or [])
        if rd:
            if rec.task_kind == "docx_integrity":
                lines.append("—— 异常文件 ——")
            elif rec.task_kind == "template_marker_validate":
                lines.append("—— 全部逐行结果 ——")
            else:
                lines.append("—— 逐行结果 ——")
            for row_index0, status, detail in rd:
                lines.append("")
                lines.append(f"【数据行 {row_index0 + 1}】{status}")
                lines.append(detail)

        if not rec.error_detail and not rd:
            lines.append("（暂无明细）")

        return summary, "\n".join(lines).rstrip() + "\n"

    def _on_copy_detail(self) -> None:
        rec = self._current_record()
        if rec is None:
            return
        summary, body = self._format_record_report(rec)
        text = f"{summary}\n\n{body}".strip() + "\n"
        QGuiApplication.clipboard().setText(text)
        QMessageBox.information(self, "已复制", "当前任务结果已复制到剪贴板。")

    def _on_open_detail_dialog(self) -> None:
        rec = self._current_record()
        if rec is None:
            return
        self._show_detail_dialog(rec)

    def _on_double_click(self, index) -> None:  # noqa: ANN001
        rec = self._current_record()
        if rec is None:
            return
        if index.column() == 5 and self._reveal_record_output(rec):
            return
        self._show_detail_dialog(rec)

    def _show_detail_dialog(self, rec: BatchGenerationTaskRecord) -> None:
        summary, body = self._format_record_report(rec)
        dlg = CopyableTextResultDialog(
            f"任务详情 — {rec.title}",
            summary,
            body,
            self,
        )
        dlg.exec()

    def _on_clear_finished(self) -> None:
        self._center.clear_finished()


__all__ = ["GenerationTaskCenterTab"]
