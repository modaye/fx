"""Word 批量生成任务中心 Tab：筛选任务列表、逐行结果与错误详情。"""

from __future__ import annotations

from PySide6.QtCore import Qt
from PySide6.QtGui import QColor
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
            "此处列出「批量生成 Word」与「Word 文件校验」等后台任务。"
            "进行中的任务亦会出现在右侧状态栏「任务」中；"
            "选中主表一行后，下方展示逐文件/逐行结果；"
            "单击成功行可在左侧树中展开并定位到该文件，并打开预览；"
            "Word 校验任务下方仅列出损坏或无法读取的文件（显示工作区内完整路径）；"
            "筛选框可按时间、数据源、标题、任务 ID、输出路径、说明、状态等子串过滤；"
            "双击主表一行可查看异常文件汇总（校验任务）或错误文本（批量生成）；"
            "在下方逐行结果表中单击某行，可在目录树中定位对应文件。",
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
        self._detail_caption = QLabel("逐行结果：", detail_wrap)
        dv.addWidget(self._detail_caption)
        self._detail_empty_hint = QLabel("", detail_wrap)
        self._detail_empty_hint.setWordWrap(True)
        self._detail_empty_hint.setProperty("secondary", True)
        self._detail_empty_hint.setVisible(False)
        dv.addWidget(self._detail_empty_hint)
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
        """逐行表中单击某行时，在目录树中展开定位并打开对应 VFS 节点。"""
        main_row = self._table.currentRow()
        if main_row < 0 or main_row >= len(self._visible_recs):
            return
        rec = self._visible_recs[main_row]
        nid = self._detail_node_id_at_visible_row(rec, row)
        if not nid:
            return
        win = self.window()
        reveal = getattr(win, "reveal_tree_node", None)
        if callable(reveal):
            reveal(nid, open_node=True)
            return
        open_fn = getattr(win, "open_tree_node", None)
        if callable(open_fn):
            open_fn(nid)

    def _detail_node_id_at_visible_row(self, rec: BatchGenerationTaskRecord, visible_row: int) -> str | None:
        rows = self._filtered_row_details(rec)
        ids = self._filtered_row_node_ids(rec)
        if visible_row < 0 or visible_row >= len(rows) or visible_row >= len(ids):
            return None
        nid = ids[visible_row]
        if rec.task_kind == "docx_integrity":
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
            self._detail_empty_hint.setVisible(False)
            return
        rec = self._visible_recs[row]
        is_integrity = rec.task_kind == "docx_integrity"
        if is_integrity:
            self._detail_caption.setText("异常 Word 文件：")
            self._detail_table.setHorizontalHeaderLabels(["序号", "状态", "完整路径"])
        else:
            self._detail_caption.setText("逐行结果（与数据表行号一致，从 1 起计）：")
            self._detail_table.setHorizontalHeaderLabels(["数据行", "状态", "说明"])

        rd = self._filtered_row_details(rec)
        if is_integrity and not rd:
            self._detail_table.setRowCount(0)
            self._detail_empty_hint.setText("本次校验未发现损坏或无法读取的文件。")
            self._detail_empty_hint.setVisible(True)
            return
        self._detail_empty_hint.setVisible(False)
        if not rd:
            self._detail_table.setRowCount(0)
            return

        def ditem(text: str, *, bad: bool = False) -> QTableWidgetItem:
            it = QTableWidgetItem(text)
            it.setFlags(it.flags() & ~Qt.ItemFlag.ItemIsEditable)
            if bad:
                it.setForeground(QColor("#c62828"))
            return it

        self._detail_table.setRowCount(len(rd))
        for i, (row_index0, status, detail) in enumerate(rd):
            bad = is_integrity
            self._detail_table.setItem(i, 0, ditem(str(row_index0 + 1), bad=bad))
            self._detail_table.setItem(i, 1, ditem(status, bad=bad))
            self._detail_table.setItem(i, 2, ditem(detail, bad=bad))

    def _on_double_click(self) -> None:
        row = self._table.currentRow()
        if row < 0 or row >= len(self._visible_recs):
            return
        rec = self._visible_recs[row]
        self._show_detail_dialog(rec)

    def _show_detail_dialog(self, rec: BatchGenerationTaskRecord) -> None:
        if rec.error_detail:
            dlg = QDialog(self)
            title_suffix = "异常文件" if rec.task_kind == "docx_integrity" else rec.data_source_name
            dlg.setWindowTitle(f"任务详情 — {title_suffix}")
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
        tip = f"{rec.title}\n{rec.summary}\n\n无异常汇总；逐行/逐文件结果见下方表格。"
        QMessageBox.information(self, "任务详情", tip)

    def _on_clear_finished(self) -> None:
        self._center.clear_finished()


__all__ = ["GenerationTaskCenterTab"]
