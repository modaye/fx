"""Word 正文比较结果对话框：变更列表、嵌入渲染预览、导出标记稿。"""

from __future__ import annotations

import shutil
import tempfile
from pathlib import Path

from PySide6.QtCore import Qt
from PySide6.QtGui import QGuiApplication
from PySide6.QtWidgets import (
    QDialog,
    QDialogButtonBox,
    QHBoxLayout,
    QLabel,
    QListWidget,
    QMessageBox,
    QPushButton,
    QSplitter,
    QVBoxLayout,
    QWidget,
)

from fx.domain.windows_filename import sanitize_windows_filename
from fx.core.vfs.service import VirtualFsService
from fx.features.document_ops.application.api import (
    WordCompareResult,
    WordCompareUnavailableError,
    format_change_list,
)
from fx.presentation.ports.host import HostShell
from fx.ui.system_open import open_local_default, write_temp_copy
from fx.ui.user_preferences import read_file_conflict_strategy
from fx.ui.widgets.word_preview_view import WordPreviewView
from fx.presentation.adapters.qt_task_runtime import attach_task_worker
from fx.presentation.adapters.qt_task_worker import request_worker_cancel
from fx.ui.workers.word_compare_worker import WordCompareJobResult, WordCompareWorker


class WordCompareDialog(QDialog):
    """展示两份 Word 的正文比较结果，并在窗口内预览高亮页面。"""

    def __init__(
        self,
        host: HostShell,
        vfs: VirtualFsService,
        left_node_id: str,
        right_node_id: str,
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent or host.widget())
        self.setWindowTitle("Word 文档比较")
        self.setMinimumSize(960, 640)
        self.resize(1180, 780)

        self._host = host
        self._vfs = vfs
        self._left_id = left_node_id
        self._right_id = right_node_id
        self._worker: WordCompareWorker | None = None
        self._work_dir = Path(tempfile.mkdtemp(prefix="fx_word_cmp_"))
        self._left_path: Path | None = None
        self._right_path: Path | None = None
        self._result: WordCompareResult | None = None
        self._marked_path: Path | None = None
        self._report_text = ""

        left_node = vfs.get(left_node_id)
        right_node = vfs.get(right_node_id)
        left_name = left_node.name if left_node else left_node_id
        right_name = right_node.name if right_node else right_node_id

        root = QVBoxLayout(self)
        root.setContentsMargins(16, 16, 16, 16)
        root.setSpacing(10)

        self._summary = QLabel(
            f"原文：{left_name}\n改稿：{right_name}\n正在比较…",
            self,
        )
        self._summary.setWordWrap(True)
        self._summary.setTextInteractionFlags(
            Qt.TextInteractionFlag.TextSelectableByMouse
            | Qt.TextInteractionFlag.TextSelectableByKeyboard
        )
        font = self._summary.font()
        font.setBold(True)
        self._summary.setFont(font)
        root.addWidget(self._summary)

        splitter = QSplitter(Qt.Orientation.Horizontal, self)
        self._changes = QListWidget(splitter)
        self._changes.setWordWrap(True)
        self._changes.setTextElideMode(Qt.TextElideMode.ElideNone)
        self._changes.setSpacing(4)
        self._changes.currentRowChanged.connect(self._on_change_selected)
        self._preview = WordPreviewView(splitter)
        splitter.addWidget(self._changes)
        splitter.addWidget(self._preview)
        splitter.setStretchFactor(0, 1)
        splitter.setStretchFactor(1, 3)
        root.addWidget(splitter, stretch=1)

        btn_row = QHBoxLayout()
        self._btn_copy = QPushButton("复制全部", self)
        self._btn_copy.setEnabled(False)
        self._btn_copy.clicked.connect(self._copy_all)
        btn_row.addWidget(self._btn_copy)

        self._btn_export = QPushButton("导出标记稿到工作区…", self)
        self._btn_export.setEnabled(False)
        self._btn_export.setToolTip(
            "复制左侧原文并写入 w:ins / w:del；不是法律 blackline。"
        )
        self._btn_export.clicked.connect(self._export_marked_to_vfs)
        btn_row.addWidget(self._btn_export)
        btn_row.addStretch(1)
        root.addLayout(btn_row)

        buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Close)
        buttons.rejected.connect(self.reject)
        buttons.accepted.connect(self.accept)
        close_btn = buttons.button(QDialogButtonBox.StandardButton.Close)
        if close_btn is not None:
            close_btn.clicked.connect(self.reject)
        root.addWidget(buttons)

        self._start_compare(left_name, right_name)

    def closeEvent(self, event) -> None:  # type: ignore[override]
        self._stop_worker()
        shutil.rmtree(self._work_dir, ignore_errors=True)
        super().closeEvent(event)

    def _start_compare(self, left_name: str, right_name: str) -> None:
        try:
            left_data = self._vfs.read_file_bytes(self._left_id)
            right_data = self._vfs.read_file_bytes(self._right_id)
        except Exception as exc:  # noqa: BLE001
            self._summary.setText(f"无法读取文件：{exc}")
            return

        self._left_path = write_temp_copy(left_name, left_data, prefix="fx_wcmp_l_")
        self._right_path = write_temp_copy(right_name, right_data, prefix="fx_wcmp_r_")
        stable_left = self._work_dir / sanitize_windows_filename(left_name, fallback="原文.docx")
        stable_right = self._work_dir / sanitize_windows_filename(
            right_name, fallback="改稿.docx"
        )
        if stable_left.name == stable_right.name:
            stable_right = stable_right.with_name(f"改稿_{stable_right.name}")
        shutil.copy2(self._left_path, stable_left)
        shutil.copy2(self._right_path, stable_right)
        self._left_path.unlink(missing_ok=True)
        self._right_path.unlink(missing_ok=True)
        self._left_path = stable_left
        self._right_path = stable_right

        marked = self._work_dir / "marked.docx"
        worker = WordCompareWorker(
            self._left_path,
            self._right_path,
            marked_output=marked,
            parent=self,
        )
        self._worker = worker
        worker.progress.connect(self._on_progress)
        worker.finished_ok.connect(self._on_finished)
        worker.failed.connect(self._on_failed)
        attach_task_worker(self, worker, name="比较 Word 文档", workspace_bound=True)
        worker.start()

    def _on_progress(self, text: str) -> None:
        current = self._summary.text().split("\n")
        head = "\n".join(current[:2]) if len(current) >= 2 else self._summary.text()
        self._summary.setText(f"{head}\n{text}")

    def _on_finished(self, job: object) -> None:
        if not isinstance(job, WordCompareJobResult):
            self._on_failed("比较结果类型不正确")
            return
        self._result = job.report
        self._marked_path = job.marked_path
        self._report_text = format_change_list(job.report)
        if job.marked_path is not None and job.unbound_count:
            self._report_text += f"\n标记稿有 {job.unbound_count} 处未能定位（已写入文末说明）。\n"
        if job.preview_error:
            self._report_text += f"\n嵌入预览失败：{job.preview_error}\n"
        elif job.preview is not None and job.preview.notes:
            self._report_text += "\n预览说明：\n" + "\n".join(
                f"- {note}" for note in job.preview.notes
            )
        self._fill_changes(job.report)
        if job.preview is not None:
            self._preview.show_preview(job.preview)
            if job.report.changes:
                self._changes.setCurrentRow(0)
        self._summary.setText(
            self._summary.text().split("\n")[0]
            + "\n"
            + self._summary.text().split("\n")[1]
            + "\n"
            + job.report.summary
        )
        self._btn_copy.setEnabled(True)
        self._btn_export.setEnabled(not job.report.identical)
        self._host.signals.status_message.emit(f"Word 比较完成：{job.report.summary}", 4000)

    def _on_failed(self, message: str) -> None:
        self._summary.setText(f"比较失败：{message}")
        self._report_text = message
        self._changes.clear()
        self._changes.addItem(message)
        if "fx-word-diff" in message:
            QMessageBox.warning(
                self,
                "缺少扩展",
                message,
            )

    def _fill_changes(self, report: WordCompareResult) -> None:
        self._changes.clear()
        if report.identical:
            self._changes.addItem("未发现可见文字差异")
            return
        for index, item in enumerate(report.changes, start=1):
            before = _short(item.before)
            after = _short(item.after)
            self._changes.addItem(
                f"{index}. [{item.status_label}] {item.location}\n"
                f"   前：{before}\n"
                f"   后：{after}"
            )

    def _on_change_selected(self, row: int) -> None:
        if self._result is None or row < 0 or row >= len(self._result.changes):
            return
        self._preview.focus_change(row)

    def _copy_all(self) -> None:
        text = getattr(self, "_report_text", "")
        if not text:
            return
        QGuiApplication.clipboard().setText(text)
        self._host.signals.status_message.emit("已复制比较结果", 2500)

    def _export_marked_to_vfs(self) -> None:
        if self._marked_path is None or not self._marked_path.is_file():
            QMessageBox.information(self, "提示", "没有可导出的标记稿（可能内容一致）。")
            return
        left_node = self._vfs.get(self._left_id)
        parent_id = (
            left_node.parent_id
            if left_node is not None and left_node.parent_id is not None
            else self._left_id
        )
        left_stem = Path(left_node.name).stem if left_node else "原文"
        out_name = sanitize_windows_filename(
            f"{left_stem}-比较标记.docx",
            fallback="比较标记.docx",
        )
        try:
            data = self._marked_path.read_bytes()
            dto = self._vfs.write_file_resolving_name_conflict(
                parent_id,
                out_name,
                data,
                conflict=read_file_conflict_strategy(),
            )
        except Exception as exc:  # noqa: BLE001
            QMessageBox.warning(self, "导出失败", str(exc))
            return
        if dto is None:
            QMessageBox.information(
                self,
                "提示",
                "未写入：同名文件已存在，且当前全局设置为「跳过」。",
            )
            return
        self._host.on_tree_node_created(parent_id, dto.id)
        QMessageBox.information(self, "完成", f"已写入工作区：{dto.name}")
        try:
            open_local_default(self._marked_path)
        except OSError:
            pass

    def _stop_worker(self) -> None:
        worker = self._worker
        self._worker = None
        if worker is None:
            return
        if worker.isRunning():
            request_worker_cancel(worker)
            if not worker.wait(3000):
                worker.setParent(None)
                worker.finished.connect(worker.deleteLater)
                return
        worker.deleteLater()


def run_word_compare_dialog(
    host: HostShell,
    vfs: VirtualFsService,
    left_node_id: str,
    right_node_id: str,
) -> None:
    """打开比较对话框；扩展缺失时给出安装提示。"""
    try:
        from fx.features.document_ops.application.api import ensure_word_diff_available

        ensure_word_diff_available()
    except WordCompareUnavailableError as exc:
        QMessageBox.warning(host.widget(), "无法比较", str(exc))
        return
    dlg = WordCompareDialog(host, vfs, left_node_id, right_node_id)
    dlg.exec()


def _short(text: str | None, limit: int = 48) -> str:
    if not text:
        return "（无）"
    compact = " ".join(text.split())
    if len(compact) <= limit:
        return compact
    return compact[: limit - 1] + "…"


__all__ = ["WordCompareDialog", "run_word_compare_dialog"]
