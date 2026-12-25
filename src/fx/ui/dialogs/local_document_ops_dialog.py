"""本机 Word / Excel / PDF 转换与合并：独立对话框（拖拽选文件 + 参数 + 结果日志）。"""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path

from PySide6.QtCore import Qt
from PySide6.QtWidgets import (
    QCheckBox,
    QDialog,
    QFileDialog,
    QFormLayout,
    QGroupBox,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QMessageBox,
    QPushButton,
    QSpinBox,
    QTextEdit,
    QVBoxLayout,
    QWidget,
)

from fx.domain.windows_filename import windows_filename_problem
from fx.ui.user_preferences import read_layer_double_pdf_dpi
from fx.ui.widgets.local_file_list_panel import LocalFileListPanel
from fx.presentation.adapters.qt_task_runtime import attach_task_worker
from fx.ui.workers.local_document_ops_worker import LocalDocumentOpKind, LocalDocumentOpsWorker


@dataclass(frozen=True, slots=True)
class _LocalDocOpUiSpec:
    """对话框展示与文件过滤配置。"""

    kind: LocalDocumentOpKind
    title: str
    drop_prompt: str
    drop_subtitle: str | None
    browse_title: str
    file_filter: str
    accept_suffixes: tuple[str, ...]
    min_files: int
    merge_mode: bool
    default_output_name: str


_OFFICE_PDF_SUFFIXES = (".docx", ".docm", ".xlsx", ".xls", ".xlsm")
_OFFICE_PDF_FILTER = (
    "Office 文档 (*.docx *.docm *.xlsx *.xls *.xlsm);;"
    "Word 文档 (*.docx *.docm);;"
    "Excel 工作簿 (*.xlsx *.xls *.xlsm);;"
    "所有文件 (*)"
)

_SPECS: dict[LocalDocumentOpKind, _LocalDocOpUiSpec] = {
    LocalDocumentOpKind.WORD_TO_PDF: _LocalDocOpUiSpec(
        LocalDocumentOpKind.WORD_TO_PDF,
        "Word/Excel 转 PDF（本机）",
        "拖拽 Word 或 Excel 文件到此处或点击选择",
        "支持 .docx / .docm / .xlsx / .xls / .xlsm，输出为同目录下的 PDF",
        "选择 Word / Excel 文件",
        _OFFICE_PDF_FILTER,
        _OFFICE_PDF_SUFFIXES,
        1,
        False,
        "merged.pdf",
    ),
    LocalDocumentOpKind.WORD_TO_DOUBLE_PDF: _LocalDocOpUiSpec(
        LocalDocumentOpKind.WORD_TO_DOUBLE_PDF,
        "Word/Excel 转双层 PDF（本机）",
        "拖拽 Word 或 Excel 文件到此处或点击选择",
        "依赖本机 Office 与 layer OCR；输出为同目录下的双层 PDF",
        "选择 Word / Excel 文件",
        _OFFICE_PDF_FILTER,
        _OFFICE_PDF_SUFFIXES,
        1,
        False,
        "merged.pdf",
    ),
    LocalDocumentOpKind.EXCEL_TO_DOUBLE_PDF: _LocalDocOpUiSpec(
        LocalDocumentOpKind.EXCEL_TO_DOUBLE_PDF,
        "Word/Excel 转双层 PDF（本机）",
        "拖拽 Word 或 Excel 文件到此处或点击选择",
        "依赖本机 Office 与 layer OCR；输出为同目录下的双层 PDF（与「转双层 PDF」相同）",
        "选择 Word / Excel 文件",
        _OFFICE_PDF_FILTER,
        _OFFICE_PDF_SUFFIXES,
        1,
        False,
        "merged.pdf",
    ),
    LocalDocumentOpKind.MERGE_DOCX: _LocalDocOpUiSpec(
        LocalDocumentOpKind.MERGE_DOCX,
        "合并 Word 文档（本机）",
        "拖拽 Word 文件到此处或点击选择",
        "至少 2 个文件；可在右侧列表拖动调整合并顺序",
        "选择 Word 文档",
        "Word 文档 (*.docx *.docm);;所有文件 (*)",
        (".docx", ".docm"),
        2,
        True,
        "merged.docx",
    ),
    LocalDocumentOpKind.MERGE_PDF: _LocalDocOpUiSpec(
        LocalDocumentOpKind.MERGE_PDF,
        "合并 PDF（本机）",
        "拖拽 PDF 文件到此处或点击选择",
        "至少 2 个文件；可在右侧列表拖动调整合并顺序",
        "选择 PDF 文件",
        "PDF 文件 (*.pdf);;所有文件 (*)",
        (".pdf",),
        2,
        True,
        "merged.pdf",
    ),
}


def _accept_suffix(path: Path, suffixes: tuple[str, ...]) -> bool:
    return path.is_file() and path.suffix.lower() in suffixes


class LocalDocumentOpsDialog(QDialog):
    """
    本机文档操作对话框。

    顶部为文件选择与列表；中部为动作相关参数；底部为处理状态与结果日志。
    """

    def __init__(
        self,
        kind: LocalDocumentOpKind,
        *,
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self._spec = _SPECS[kind]
        self._kind = kind
        self._worker: LocalDocumentOpsWorker | None = None

        self.setWindowTitle(self._spec.title)
        self.setMinimumSize(560, 480)
        self.resize(720, 520)
        self._build_ui()
        self._update_start_enabled()

    def _build_ui(self) -> None:
        layout = QVBoxLayout(self)
        layout.setSpacing(12)

        spec = self._spec
        self._file_panel = LocalFileListPanel(
            drop_prompt=spec.drop_prompt,
            drop_subtitle=spec.drop_subtitle,
            browse_title=spec.browse_title,
            file_filter=spec.file_filter,
            accept_path=lambda p: _accept_suffix(p, spec.accept_suffixes),
            reorder_enabled=spec.merge_mode,
            parent=self,
        )
        self._file_panel.files_changed.connect(self._update_start_enabled)
        self._file_panel.files_changed.connect(self._sync_output_dir_from_files)
        layout.addWidget(self._file_panel, stretch=2)

        self._options_box = QGroupBox("参数")
        options_layout = QVBoxLayout(self._options_box)
        self._options_form = QFormLayout()
        options_layout.addLayout(self._options_form)

        self._overwrite = QCheckBox("覆盖已存在的输出文件")
        self._overwrite.setToolTip("未勾选时，若目标文件已存在将自动在文件名后加序号")
        options_layout.addWidget(self._overwrite)

        self._dpi_spin: QSpinBox | None = None
        self._output_dir_edit: QLineEdit | None = None
        self._output_name_edit: QLineEdit | None = None

        if self._kind in (
            LocalDocumentOpKind.WORD_TO_DOUBLE_PDF,
            LocalDocumentOpKind.EXCEL_TO_DOUBLE_PDF,
        ):
            self._dpi_spin = QSpinBox()
            self._dpi_spin.setRange(72, 1200)
            self._dpi_spin.setSingleStep(50)
            self._dpi_spin.setSuffix(" DPI")
            self._dpi_spin.setValue(read_layer_double_pdf_dpi())
            self._options_form.addRow("栅格化分辨率", self._dpi_spin)
            hint = QLabel("DPI 越高越清晰，文件更大、耗时更长。")
            hint.setWordWrap(True)
            hint.setProperty("secondary", True)
            options_layout.addWidget(hint)

        if spec.merge_mode:
            self._output_dir_edit = QLineEdit(str(Path.home()))
            dir_row = QHBoxLayout()
            dir_row.addWidget(self._output_dir_edit, stretch=1)
            btn_dir = QPushButton("浏览…")
            btn_dir.clicked.connect(self._pick_output_dir)
            dir_row.addWidget(btn_dir)
            self._options_form.addRow("输出目录", dir_row)

            self._output_name_edit = QLineEdit(spec.default_output_name)
            self._options_form.addRow("输出文件名", self._output_name_edit)
            order_hint = QLabel("合并顺序与右侧列表一致，可在列表内拖动调整。")
            order_hint.setWordWrap(True)
            order_hint.setProperty("secondary", True)
            options_layout.addWidget(order_hint)

        layout.addWidget(self._options_box)

        log_label = QLabel("状态与结果")
        log_label.setProperty("heading", True)
        layout.addWidget(log_label)

        self._log = QTextEdit()
        self._log.setReadOnly(True)
        self._log.setPlaceholderText("处理进度与输出路径将显示在这里…")
        self._log.setMinimumHeight(120)
        layout.addWidget(self._log, stretch=1)

        self._status_label = QLabel("就绪")
        self._status_label.setProperty("secondary", True)
        layout.addWidget(self._status_label)

        btn_row = QHBoxLayout()
        btn_row.addStretch()
        self._btn_start = QPushButton("开始处理")
        self._btn_start.setDefault(True)
        self._btn_start.clicked.connect(self._on_start)
        btn_row.addWidget(self._btn_start)

        btn_close = QPushButton("关闭")
        btn_close.clicked.connect(self.reject)
        btn_row.addWidget(btn_close)
        layout.addLayout(btn_row)

    def _append_log(self, text: str) -> None:
        self._log.append(text)
        sb = self._log.verticalScrollBar()
        if sb is not None:
            sb.setValue(sb.maximum())

    def _set_busy(self, busy: bool) -> None:
        self._file_panel.set_enabled(not busy)
        self._options_box.setEnabled(not busy)
        self._btn_start.setEnabled(not busy and self._can_start())

    def _can_start(self) -> bool:
        return len(self._file_panel.paths()) >= self._spec.min_files

    def _update_start_enabled(self) -> None:
        if self._worker is not None and self._worker.isRunning():
            return
        self._btn_start.setEnabled(self._can_start())

    def _sync_output_dir_from_files(self) -> None:
        """合并类操作：将输出目录切换为列表中最后一个源文件所在目录。"""
        if self._output_dir_edit is None:
            return
        paths = self._file_panel.paths()
        if not paths:
            return
        self._output_dir_edit.setText(str(paths[-1].parent))

    def _pick_output_dir(self) -> None:
        if self._output_dir_edit is None:
            return
        start = self._output_dir_edit.text().strip() or str(Path.home())
        chosen = QFileDialog.getExistingDirectory(self, "选择输出目录", start)
        if chosen:
            self._output_dir_edit.setText(chosen)

    def _resolve_merge_output_path(self) -> Path | None:
        if self._output_dir_edit is None or self._output_name_edit is None:
            return None
        out_dir = Path(self._output_dir_edit.text().strip() or ".")
        name = self._output_name_edit.text().strip()
        if not name:
            QMessageBox.warning(self, self._spec.title, "请填写输出文件名。")
            return None
        problem = windows_filename_problem(Path(name).name)
        if problem:
            QMessageBox.warning(self, "无法使用该文件名", problem)
            return None
        if not out_dir.is_dir():
            QMessageBox.warning(self, self._spec.title, f"输出目录不存在：\n{out_dir}")
            return None
        return out_dir / name

    def _on_start(self) -> None:
        sources = self._file_panel.paths()
        if len(sources) < self._spec.min_files:
            QMessageBox.information(
                self,
                self._spec.title,
                f"请至少选择 {self._spec.min_files} 个文件。",
            )
            return

        output_path: Path | None = None
        if self._spec.merge_mode:
            output_path = self._resolve_merge_output_path()
            if output_path is None:
                return

        dpi = self._dpi_spin.value() if self._dpi_spin is not None else read_layer_double_pdf_dpi()
        self._log.clear()
        self._append_log(f"开始：{self._spec.title}")
        self._status_label.setText("处理中…")
        self._set_busy(True)

        worker = LocalDocumentOpsWorker(
            self._kind,
            sources,
            output_path=output_path,
            dpi=dpi,
            overwrite=self._overwrite.isChecked(),
            parent=self,
        )
        self._worker = worker
        worker.log_line.connect(self._append_log)
        worker.progress.connect(self._on_progress)
        worker.finished_ok.connect(self._on_finished_ok)
        worker.failed.connect(self._on_failed)
        worker.finished.connect(self._on_worker_finished)
        attach_task_worker(
            self,
            worker,
            name=self._spec.title,
            workspace_bound=False,
        )
        worker.start()

    def _on_progress(self, current: int, total: int, text: str) -> None:
        if total > 0:
            self._status_label.setText(f"{text}（{current}/{total}）")
        else:
            self._status_label.setText(text)

    def _on_finished_ok(self, outputs: list) -> None:
        self._status_label.setText("处理完成")
        self._append_log("—— 全部完成 ——")
        for p in outputs:
            self._append_log(f"输出：{p}")

    def _on_failed(self, message: str) -> None:
        self._status_label.setText("失败")
        self._append_log(f"错误：{message}")
        QMessageBox.warning(self, self._spec.title, message)

    def _on_worker_finished(self) -> None:
        self._set_busy(False)
        if self._worker is not None:
            self._worker.deleteLater()
            self._worker = None

    def closeEvent(self, event) -> None:  # type: ignore[override]
        if self._worker is not None and self._worker.isRunning():
            QMessageBox.information(
                self,
                self._spec.title,
                "处理尚未结束，请等待完成后再关闭。",
            )
            event.ignore()
            return
        super().closeEvent(event)


def show_local_document_ops_dialog(
    kind: LocalDocumentOpKind,
    *,
    parent: QWidget | None = None,
) -> None:
    """以非模态方式打开本机文档操作对话框。"""
    dlg = LocalDocumentOpsDialog(kind, parent=parent)
    dlg.setAttribute(Qt.WidgetAttribute.WA_DeleteOnClose)
    dlg.setWindowModality(Qt.WindowModality.WindowModal)
    dlg.show()


__all__ = [
    "LocalDocumentOpsDialog",
    "show_local_document_ops_dialog",
]
