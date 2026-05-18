"""Word 批量生成任务中心 Tab：筛选任务列表、逐行结果与错误详情。"""

from __future__ import annotations

from PySide6.QtCore import Qt
from PySide6.QtWidgets import (
    QAbstractItemView,
    QDialog,
    QDialogButtonBox,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QLineEdit,
    QMessageBox,
    QPlainTextEdit,
    QPushButton,
    QSplitter,
    QTableWidget,
    QTableWidgetItem,
    QVBoxLayout,
    QWidget,
)

from fx.domain.generation_tasks import BatchGenerationTaskRecord
from fx.ui.generation_task_center import GenerationTaskCenter


class GenerationTaskCenterTab(QWidget):
    """
    展示 :class:`~fx.ui.generation_task_center.GenerationTaskCenter` 中的记录；
    支持关键字筛选、主表选中后下方展示逐行状态；与状态栏任务按钮互补。
    """

    def __init__(self, center: GenerationTaskCenter, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._center = center
        self._visible_recs: list[BatchGenerationTaskRecord] = []

        layout = QVBoxLayout(self)
        layout.setContentsMargins(8, 8, 8, 8)
        layout.setSpacing(8)

        hint = QLabel(
            "此处列出从数据表触发的「批量生成 Word」任务。"
            "进行中的任务亦会出现在右侧状态栏「任务」中；"
            "选中主表一行后，下方展示该次任务的逐行结果；"
            "筛选框可按时间、数据源、标题、任务 ID、输出路径、说明、状态等子串过滤；"
            "双击主表一行可查看汇总错误文本（若有）；"
            "逐行结果「说明」列：成功行为输出文件在工作区中的完整虚拟路径，其它状态为原始说明；"
            "在下方逐行结果表中单击「成功」所在行，可在目录树中打开该行对应的输出文件（与树单击相同）。",
            self,
        )
        hint.setWordWrap(True)
        hint.setProperty("secondary", True)
        layout.addWidget(hint)

        row = QHBoxLayout()
        self._btn_clear = QPushButton("清除已结束任务", self)
        self._btn_clear.clicked.connect(self._on_clear_finished)
        row.addWidget(self._btn_clear)
        row.addStretch()
        layout.addLayout(row)

        filter_row = QHBoxLayout()
        filter_row.addWidget(QLabel("筛选：", self))
        self._filter_edit = QLineEdit(self)
        self._filter_edit.setPlaceholderText("输入关键字，匹配时间 / 数据源 / 标题 / 任务 ID / 输出路径 / 说明 / 状态…")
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
        self._table.itemSelectionChanged.connect(self._on_main_selection_changed)

        detail_wrap = QWidget(splitter)
        dv = QVBoxLayout(detail_wrap)
        dv.setContentsMargins(0, 4, 0, 0)
        dv.setSpacing(4)
        dv.addWidget(QLabel("逐行结果（与数据表行号一致，从 1 起计）：", detail_wrap))
        self._detail_table = QTableWidget(detail_wrap)
        self._detail_table.setColumnCount(3)
        self._detail_table.setHorizontalHeaderLabels(["数据行", "状态", "说明"])
        self._detail_table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self._detail_table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self._detail_table.verticalHeader().setVisible(False)
        dh = self._detail_table.horizontalHeader()
        dh.setSectionResizeMode(0, QHeaderView.ResizeMode.ResizeToContents)
        dh.setSectionResizeMode(1, QHeaderView.ResizeMode.ResizeToContents)
        dh.setSectionResizeMode(2, QHeaderView.ResizeMode.Stretch)
        self._detail_table.cellClicked.connect(self._on_detail_cell_clicked)
        dv.addWidget(self._detail_table)

        splitter.addWidget(self._table)
        splitter.addWidget(detail_wrap)
        splitter.setStretchFactor(0, 3)
        splitter.setStretchFactor(1, 2)
        splitter.setSizes([360, 220])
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

    def _on_detail_cell_clicked(self, row: int, _col: int) -> None:
        """逐行表中单击某行时，若该行批量结果为「成功」则打开对应输出文件节点。"""
        main_row = self._table.currentRow()
        if main_row < 0 or main_row >= len(self._visible_recs):
            return
        rec = self._visible_recs[main_row]
        ids = rec.row_detail_output_node_ids
        if ids is None or row < 0 or row >= len(ids):
            return
        nid = ids[row]
        if not isinstance(nid, str) or not nid:
            return
        win = self.window()
        fn = getattr(win, "open_tree_node", None)
        if callable(fn):
            fn(nid)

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
        row = self._table.currentRow()
        if row < 0 or row >= len(self._visible_recs):
            self._detail_table.setRowCount(0)
            return
        rec = self._visible_recs[row]
        rd = rec.row_details
        if not rd:
            self._detail_table.setRowCount(0)
            return

        def ditem(text: str) -> QTableWidgetItem:
            it = QTableWidgetItem(text)
            it.setFlags(it.flags() & ~Qt.ItemFlag.ItemIsEditable)
            return it

        self._detail_table.setRowCount(len(rd))
        for i, (row_index0, status, detail) in enumerate(rd):
            self._detail_table.setItem(i, 0, ditem(str(row_index0 + 1)))
            self._detail_table.setItem(i, 1, ditem(status))
            self._detail_table.setItem(i, 2, ditem(detail))

    def _on_double_click(self) -> None:
        row = self._table.currentRow()
        if row < 0 or row >= len(self._visible_recs):
            return
        rec = self._visible_recs[row]
        self._show_detail_dialog(rec)

    def _show_detail_dialog(self, rec: BatchGenerationTaskRecord) -> None:
        if rec.error_detail:
            dlg = QDialog(self)
            dlg.setWindowTitle(f"任务详情 — {rec.data_source_name}")
            dlg.resize(560, 360)
            v = QVBoxLayout(dlg)
            body = QPlainTextEdit(rec.error_detail, dlg)
            body.setReadOnly(True)
            v.addWidget(body)
            bb = QDialogButtonBox(QDialogButtonBox.StandardButton.Ok)
            bb.accepted.connect(dlg.accept)
            v.addWidget(bb)
            dlg.exec()
            return
        tip = f"{rec.title}\n{rec.summary}\n\n无错误汇总文本；逐行结果见下方表格。"
        QMessageBox.information(self, "任务详情", tip)

    def _on_clear_finished(self) -> None:
        self._center.clear_finished()


__all__ = ["GenerationTaskCenterTab"]
