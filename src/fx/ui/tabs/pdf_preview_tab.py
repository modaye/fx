"""PDF 内置预览：对齐 py-tplx ``PdfPreviewTab``（QtPdf + 完整工具条）。"""

from __future__ import annotations

from pathlib import Path

from PySide6.QtCore import QMargins, QPointF, Qt, QTimer
from PySide6.QtGui import QIntValidator
from PySide6.QtPdf import QPdfDocument
from PySide6.QtPdfWidgets import QPdfView
from PySide6.QtWidgets import (
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QMessageBox,
    QPushButton,
    QStackedWidget,
    QVBoxLayout,
    QWidget,
)

from fx.services.virtual_fs import VirtualFsService
from fx.ui.signals import AppSignals
from fx.ui.system_open import open_local_default, write_temp_copy
from fx.ui.tabs.preview_toolbar_styles import TOOLBAR_BUTTON_STYLE
from fx.ui.widgets.busy_indicator import BusyLoadingPanel
from fx.ui.widgets.interactive_pdf_view import InteractivePdfView
from fx.ui.workers.pdf_preview_prepare_worker import PdfPreviewPrepareWorker


class PdfPreviewTab(QWidget):
    """
    虚拟文件节点 PDF 预览：落地临时文件后以 QtPdf 渲染。

    工具条与交互与 ``py_tplx.ui.tabs.file_preview_tabs.PdfPreviewTab`` 对齐。
    """

    def __init__(
        self,
        node_id: str,
        vfs: VirtualFsService,
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self._node_id = node_id
        self._vfs = vfs
        self._local_path: Path | None = None
        self._signals: AppSignals | None = getattr(parent, "signals", None) if parent else None

        node = self._vfs.get(self._node_id)
        self._display_name = node.name if node else f"{self._node_id}.pdf"

        self._zoom_percent = 100
        self._is_multi_page = True

        self._pdf_prepare_worker: PdfPreviewPrepareWorker | None = None
        self._pdf_load_seq: int = 0

        self._setup_ui()

    def _materialize(self) -> Path:
        if self._local_path is not None:
            return self._local_path
        node = self._vfs.get(self._node_id)
        name = node.name if node else "preview.pdf"
        data = self._vfs.read_file_bytes(self._node_id)
        self._local_path = write_temp_copy(name, data, prefix="fx_pdf_")
        return self._local_path

    def _emit_status(self, msg: str, timeout_ms: int = 4000) -> None:
        if self._signals is not None:
            self._signals.status_message.emit(msg, timeout_ms)

    def _setup_ui(self) -> None:
        layout = QVBoxLayout(self)
        layout.setContentsMargins(20, 20, 20, 20)
        layout.setSpacing(12)

        self._stack = QStackedWidget(self)
        self._busy_panel = BusyLoadingPanel(
            self._stack,
            title="正在加载 PDF",
            subtitle="大文件可能需要几秒钟；界面就绪后将自动显示文档。",
            show_bar=True,
        )
        self._stack.addWidget(self._busy_panel)

        self._content_widget = QWidget(self._stack)
        content_layout = QVBoxLayout(self._content_widget)
        content_layout.setContentsMargins(0, 0, 0, 0)
        content_layout.setSpacing(12)

        toolbar = QHBoxLayout()
        toolbar.setContentsMargins(0, 0, 0, 0)

        self._mode_label = QLabel("PDF 预览", self)
        self._mode_label.setStyleSheet("color: #757575; font-size: 12px;")
        toolbar.addWidget(self._mode_label)

        self._prev_page_btn = QPushButton("上一页", self)
        self._prev_page_btn.setStyleSheet(TOOLBAR_BUTTON_STYLE)
        self._prev_page_btn.setToolTip("上一页")
        self._prev_page_btn.clicked.connect(self._go_prev_page)
        toolbar.addWidget(self._prev_page_btn)

        self._next_page_btn = QPushButton("下一页", self)
        self._next_page_btn.setStyleSheet(TOOLBAR_BUTTON_STYLE)
        self._next_page_btn.setToolTip("下一页")
        self._next_page_btn.clicked.connect(self._go_next_page)
        toolbar.addWidget(self._next_page_btn)

        self._page_edit = QLineEdit("1", self)
        self._page_edit.setFixedWidth(48)
        self._page_edit.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self._page_edit.setValidator(QIntValidator(1, 999_999, self))
        self._page_edit.returnPressed.connect(self._jump_to_page_from_input)
        toolbar.addWidget(self._page_edit)

        self._page_total_label = QLabel("/ 0", self)
        self._page_total_label.setStyleSheet("color: #616161; font-size: 12px;")
        toolbar.addWidget(self._page_total_label)

        self._jump_btn = QPushButton("跳转", self)
        self._jump_btn.setStyleSheet(TOOLBAR_BUTTON_STYLE)
        self._jump_btn.setToolTip("跳转到输入页码")
        self._jump_btn.clicked.connect(self._jump_to_page_from_input)
        toolbar.addWidget(self._jump_btn)

        zoom_out_btn = QPushButton("-", self)
        zoom_out_btn.setStyleSheet(TOOLBAR_BUTTON_STYLE)
        zoom_out_btn.setToolTip("缩小")
        zoom_out_btn.setFixedWidth(30)
        zoom_out_btn.clicked.connect(self._zoom_out)
        toolbar.addWidget(zoom_out_btn)

        self._zoom_label = QLabel("100%", self)
        self._zoom_label.setMinimumWidth(52)
        self._zoom_label.setStyleSheet("color: #616161; font-size: 12px;")
        toolbar.addWidget(self._zoom_label)

        zoom_in_btn = QPushButton("+", self)
        zoom_in_btn.setStyleSheet(TOOLBAR_BUTTON_STYLE)
        zoom_in_btn.setToolTip("放大")
        zoom_in_btn.setFixedWidth(30)
        zoom_in_btn.clicked.connect(self._zoom_in)
        toolbar.addWidget(zoom_in_btn)

        self._actual_size_btn = QPushButton("100%", self)
        self._actual_size_btn.setStyleSheet(TOOLBAR_BUTTON_STYLE)
        self._actual_size_btn.setToolTip("实际大小")
        self._actual_size_btn.clicked.connect(self._set_actual_size)
        toolbar.addWidget(self._actual_size_btn)

        self._fit_width_btn = QPushButton("适合宽度", self)
        self._fit_width_btn.setStyleSheet(TOOLBAR_BUTTON_STYLE)
        self._fit_width_btn.setToolTip("按宽度适配")
        self._fit_width_btn.clicked.connect(self._set_fit_width)
        toolbar.addWidget(self._fit_width_btn)

        self._fit_page_btn = QPushButton("适合页面", self)
        self._fit_page_btn.setStyleSheet(TOOLBAR_BUTTON_STYLE)
        self._fit_page_btn.setToolTip("整页适配")
        self._fit_page_btn.clicked.connect(self._set_fit_page)
        toolbar.addWidget(self._fit_page_btn)

        self._page_mode_btn = QPushButton("切换单页", self)
        self._page_mode_btn.setStyleSheet(TOOLBAR_BUTTON_STYLE)
        self._page_mode_btn.setToolTip("在单页/多页模式间切换")
        self._page_mode_btn.clicked.connect(self._toggle_page_mode)
        toolbar.addWidget(self._page_mode_btn)

        toolbar.addStretch()

        self._open_btn = QPushButton("使用关联应用打开", self)
        self._open_btn.setStyleSheet(TOOLBAR_BUTTON_STYLE)
        self._open_btn.clicked.connect(self._open_in_default_app)
        toolbar.addWidget(self._open_btn)

        toolbar_widget = QWidget(self._content_widget)
        toolbar_widget.setLayout(toolbar)
        toolbar_widget.setStyleSheet(
            "background: #F5F5F5; border-bottom: 1px solid #E0E0E0;",
        )
        toolbar_widget.setFixedHeight(36)
        content_layout.addWidget(toolbar_widget)

        self._status = QLabel("", self._content_widget)
        self._status.setStyleSheet("color: #757575; font-size: 13px; padding: 8px;")
        content_layout.addWidget(self._status)

        self._document = QPdfDocument(self)
        self._view = InteractivePdfView(self._change_zoom_by_step, self._content_widget)
        self._view.setDocument(self._document)
        self._view.setPageMode(QPdfView.PageMode.MultiPage)
        self._view.setZoomMode(QPdfView.ZoomMode.FitInView)
        self._view.setPageSpacing(12)
        self._view.setDocumentMargins(QMargins(12, 12, 12, 12))
        self._view.setStyleSheet(
            "background-color: #FFFFFF; border: 1px solid #E0E0E0; border-radius: 6px;",
        )
        content_layout.addWidget(self._view)
        self._stack.addWidget(self._content_widget)
        layout.addWidget(self._stack)
        self._stack.setCurrentWidget(self._busy_panel)

        self._update_zoom_label()
        self._bind_page_navigator_events()
        self._status.setText("")
        QTimer.singleShot(0, self._begin_pdf_prepare)

    def _begin_pdf_prepare(self) -> None:
        try:
            data = self._vfs.read_file_bytes(self._node_id)
        except Exception as exc:  # noqa: BLE001
            QMessageBox.warning(self, "打开失败", f"无法读取 PDF 文件:\n{exc}")
            self._stack.setCurrentWidget(self._content_widget)
            return

        self._pdf_load_seq += 1
        seq = self._pdf_load_seq
        w = PdfPreviewPrepareWorker(data, filename_hint=self._display_name, parent=self)
        self._pdf_prepare_worker = w
        w.finished_ok.connect(lambda path, s=seq: self._on_pdf_temp_ready(path, s))
        w.failed.connect(lambda msg, s=seq: self._on_pdf_prepare_failed(msg, s))
        w.finished.connect(self._on_pdf_prepare_worker_finished)
        w.start()

    def _on_pdf_temp_ready(self, path_str: str, seq: int) -> None:
        path = Path(path_str)
        if seq != self._pdf_load_seq:
            try:
                path.unlink(missing_ok=True)
            except OSError:
                pass
            return

        load_error = self._document.load(str(path))
        if load_error != QPdfDocument.Error.None_:
            try:
                path.unlink(missing_ok=True)
            except OSError:
                pass
            QMessageBox.warning(
                self,
                "打开失败",
                self._build_pdf_load_error_message(load_error),
            )
            self._stack.setCurrentWidget(self._content_widget)
            return

        if self._local_path is not None and self._local_path.exists() and path.resolve() != self._local_path.resolve():
            try:
                self._local_path.unlink()
            except OSError:
                pass
        self._local_path = path

        self._stack.setCurrentWidget(self._content_widget)
        total = self._document.pageCount()
        self._status.setText(f"当前文件: {self._display_name}，共 {total} 页")
        self._page_total_label.setText(f"/ {total}")
        self._page_edit.setText("1")
        self._update_page_controls()
        self._zoom_percent = max(25, min(400, int(round(self._view.zoomFactor() * 100))))
        self._emit_status(f"已预览 PDF 文件: {self._display_name}")

    def _on_pdf_prepare_failed(self, message: str, seq: int) -> None:
        if seq != self._pdf_load_seq:
            return
        QMessageBox.warning(self, "打开失败", f"无法准备 PDF 临时文件:\n{message}")
        self._stack.setCurrentWidget(self._content_widget)

    def _on_pdf_prepare_worker_finished(self) -> None:
        self._pdf_prepare_worker = None

    def _build_pdf_load_error_message(self, load_error: QPdfDocument.Error) -> str:
        status_name = getattr(self._document.status(), "name", str(self._document.status()))
        error_name = getattr(load_error, "name", str(load_error))
        return (
            "Qt PDF 组件无法加载文件。\n"
            f"错误: {error_name}\n"
            f"状态: {status_name}"
        )

    def _zoom_in(self) -> None:
        self._set_zoom_percent(self._zoom_percent + 10)

    def _zoom_out(self) -> None:
        self._set_zoom_percent(self._zoom_percent - 10)

    def _set_actual_size(self) -> None:
        self._set_zoom_percent(100)

    def _set_fit_width(self) -> None:
        self._view.setZoomMode(QPdfView.ZoomMode.FitToWidth)
        self._zoom_label.setText("适合宽度")

    def _set_fit_page(self) -> None:
        self._view.setZoomMode(QPdfView.ZoomMode.FitInView)
        self._zoom_label.setText("适合页面")

    def _toggle_page_mode(self) -> None:
        self._is_multi_page = not self._is_multi_page
        if self._is_multi_page:
            self._view.setPageMode(QPdfView.PageMode.MultiPage)
            self._page_mode_btn.setText("切换单页")
        else:
            self._view.setPageMode(QPdfView.PageMode.SinglePage)
            self._page_mode_btn.setText("切换多页")

    def _set_zoom_percent(self, percent: int) -> None:
        percent = max(25, min(400, int(percent)))
        self._zoom_percent = percent
        self._view.setZoomMode(QPdfView.ZoomMode.Custom)
        self._view.setZoomFactor(percent / 100.0)
        self._update_zoom_label()

    def _change_zoom_by_step(self, step: int) -> None:
        self._set_zoom_percent(self._zoom_percent + step)

    def _update_zoom_label(self) -> None:
        self._zoom_label.setText(f"{self._zoom_percent}%")

    def _go_prev_page(self) -> None:
        self._go_to_page(self._current_page() - 1)

    def _go_next_page(self) -> None:
        self._go_to_page(self._current_page() + 1)

    def _jump_to_page_from_input(self) -> None:
        text = self._page_edit.text().strip()
        if not text:
            return
        self._go_to_page(int(text) - 1)

    def _go_to_page(self, page_index: int) -> None:
        total = self._document.pageCount()
        if total <= 0:
            return
        target = max(0, min(total - 1, page_index))
        navigator = self._get_page_navigator()
        if navigator is None:
            return
        zoom = self._view.zoomFactor()
        try:
            navigator.jump(target, QPointF(0, 0), zoom)
        except TypeError:
            try:
                navigator.jump(target, QPointF(0, 0))
            except TypeError:
                navigator.jump(target)
        self._update_page_controls()

    def _current_page(self) -> int:
        navigator = self._get_page_navigator()
        if navigator is None:
            return 0
        current = getattr(navigator, "currentPage", None)
        if callable(current):
            return int(current())
        return 0

    def _bind_page_navigator_events(self) -> None:
        navigator = self._get_page_navigator()
        if navigator is None:
            return
        signal = getattr(navigator, "currentPageChanged", None)
        if signal is not None:
            try:
                signal.connect(self._on_current_page_changed)
            except Exception:
                pass

    def _on_current_page_changed(self, page: int) -> None:
        self._page_edit.setText(str(page + 1))
        self._update_page_controls()

    def _update_page_controls(self) -> None:
        total = self._document.pageCount()
        has_pages = total > 0
        current = self._current_page()
        self._prev_page_btn.setEnabled(has_pages and current > 0)
        self._next_page_btn.setEnabled(has_pages and current < total - 1)
        self._page_edit.setEnabled(has_pages)
        self._jump_btn.setEnabled(has_pages)
        if has_pages:
            self._page_edit.setText(str(current + 1))
            self._page_total_label.setText(f"/ {total}")
        else:
            self._page_total_label.setText("/ 0")

    def _get_page_navigator(self) -> object | None:
        if hasattr(self._view, "pageNavigator"):
            return self._view.pageNavigator()
        return None

    def reload_from_vfs(self, *, source_path: Path | None = None) -> None:
        """VFS 已同步后，更新临时 PDF 并重新载入视图。"""
        self._stack.setCurrentWidget(self._busy_panel)
        try:
            data = self._vfs.read_file_bytes(self._node_id)
        except Exception as exc:  # noqa: BLE001
            QMessageBox.warning(self, "刷新失败", f"无法读取工作区文件:\n{exc}")
            self._stack.setCurrentWidget(self._content_widget)
            return
        if self._local_path is not None and self._local_path.exists():
            try:
                same_source = source_path is not None and self._local_path.resolve() == source_path.resolve()
            except OSError:
                same_source = False
            if not same_source:
                self._local_path.write_bytes(data)
            err = self._document.load(str(self._local_path))
            if err != QPdfDocument.Error.None_:
                QMessageBox.warning(self, "刷新失败", self._build_pdf_load_error_message(err))
                self._stack.setCurrentWidget(self._content_widget)
                return
            self._stack.setCurrentWidget(self._content_widget)
            self._update_page_controls()
            self._emit_status("已从外部编辑更新 PDF", 3500)
            return
        self._local_path = None
        self._begin_pdf_prepare()

    def _open_in_default_app(self) -> None:
        try:
            path = self._materialize()
            open_local_default(path)
            reg = getattr(self.window(), "register_external_temp_open", None)
            if callable(reg):
                reg(self._node_id, path)
            self._emit_status(f"已在系统默认应用中打开: {self._display_name}")
        except OSError as exc:
            QMessageBox.warning(
                self,
                "打开失败",
                f"无法调用系统默认应用打开文件:\n{exc}",
            )

    def closeEvent(self, event) -> None:  # type: ignore[override]
        self._pdf_load_seq += 1
        if self._pdf_prepare_worker is not None and self._pdf_prepare_worker.isRunning():
            self._pdf_prepare_worker.wait(120_000)
        if self._local_path is not None:
            unreg = getattr(self.window(), "unregister_external_temp_path", None)
            if callable(unreg):
                unreg(self._local_path)
            if self._local_path.exists():
                try:
                    self._local_path.unlink()
                except OSError:
                    pass
            self._local_path = None
        super().closeEvent(event)


__all__ = ["PdfPreviewTab"]
