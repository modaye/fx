"""可复用的 QtPdf 预览面板（工具条 + 翻页 + 缩放），供 PDF/Word 预览 Tab 共用。"""

from __future__ import annotations

from pathlib import Path

from PySide6.QtCore import QMargins, QPointF, Qt
from PySide6.QtGui import QIntValidator
from PySide6.QtPdf import QPdfDocument
from PySide6.QtPdfWidgets import QPdfView
from PySide6.QtWidgets import (
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QPushButton,
    QVBoxLayout,
    QWidget,
)

from fx.ui.tabs.preview_toolbar_styles import TOOLBAR_BUTTON_STYLE
from fx.ui.widgets.interactive_pdf_view import InteractivePdfView


class PdfViewerPanel(QWidget):
    """
    内嵌 ``QPdfDocument`` + ``InteractivePdfView`` 及完整预览工具条。

    宿主负责准备 PDF 文件路径（VFS 落地或 docx2pdf 临时文件），调用 :meth:`load_pdf` 载入。
    """

    def __init__(
        self,
        parent: QWidget | None = None,
        *,
        mode_label: str = "PDF 预览",
        show_open_external: bool = True,
    ) -> None:
        super().__init__(parent)
        self._mode_label_text = mode_label
        self._show_open_external = show_open_external
        self._zoom_percent = 100
        self._is_multi_page = True
        self._loaded_path: Path | None = None
        self._open_external_callback = None

        self._document = QPdfDocument(self)
        self._setup_ui()

    def set_open_external_handler(self, handler) -> None:
        """设置「使用关联应用打开」回调；未设置时按钮禁用。"""
        self._open_external_callback = handler
        self._open_btn.setEnabled(handler is not None)

    def set_mode_label(self, text: str) -> None:
        self._mode_label_text = text
        self._mode_label.setText(text)

    def set_status_text(self, text: str) -> None:
        self._status.setText(text)

    def document(self) -> QPdfDocument:
        return self._document

    def loaded_path(self) -> Path | None:
        return self._loaded_path

    def load_pdf(self, path: Path) -> QPdfDocument.Error:
        """载入 PDF；返回 ``QPdfDocument.Error.None_`` 表示成功。"""
        self._loaded_path = path
        err = self._document.load(str(path))
        if err == QPdfDocument.Error.None_:
            total = self._document.pageCount()
            self._page_total_label.setText(f"/ {total}")
            self._page_edit.setText("1")
            self._update_page_controls()
            self._zoom_percent = max(25, min(400, int(round(self._view.zoomFactor() * 100))))
            self._update_zoom_label()
        return err

    def build_load_error_message(self, load_error: QPdfDocument.Error) -> str:
        status_name = getattr(self._document.status(), "name", str(self._document.status()))
        error_name = getattr(load_error, "name", str(load_error))
        return (
            "Qt PDF 组件无法加载文件。\n"
            f"错误: {error_name}\n"
            f"状态: {status_name}"
        )

    def _setup_ui(self) -> None:
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(12)

        toolbar = QHBoxLayout()
        toolbar.setContentsMargins(0, 0, 0, 0)

        self._mode_label = QLabel(self._mode_label_text, self)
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
        self._open_btn.clicked.connect(self._on_open_external)
        self._open_btn.setVisible(self._show_open_external)
        toolbar.addWidget(self._open_btn)

        toolbar_widget = QWidget(self)
        toolbar_widget.setLayout(toolbar)
        toolbar_widget.setStyleSheet(
            "background: #F5F5F5; border-bottom: 1px solid #E0E0E0;",
        )
        toolbar_widget.setFixedHeight(36)
        layout.addWidget(toolbar_widget)

        self._status = QLabel("", self)
        self._status.setStyleSheet("color: #757575; font-size: 13px; padding: 8px;")
        layout.addWidget(self._status)

        self._view = InteractivePdfView(self._change_zoom_by_step, self)
        self._view.setDocument(self._document)
        self._view.setPageMode(QPdfView.PageMode.MultiPage)
        self._view.setZoomMode(QPdfView.ZoomMode.FitInView)
        self._view.setPageSpacing(12)
        self._view.setDocumentMargins(QMargins(12, 12, 12, 12))
        self._view.setStyleSheet(
            "background-color: #FFFFFF; border: 1px solid #E0E0E0; border-radius: 6px;",
        )
        layout.addWidget(self._view, 1)

        self._update_zoom_label()
        self._bind_page_navigator_events()

    def _on_open_external(self) -> None:
        if self._open_external_callback is not None:
            self._open_external_callback()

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


__all__ = ["PdfViewerPanel"]
