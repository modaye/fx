"""Word 预览 Tab：默认 ``docx2pdf`` 转 PDF 后由 QtPdf 显示；失败时可回退 Mammoth HTML。"""

from __future__ import annotations

import logging
import os
import tempfile
from pathlib import Path

from PySide6.QtCore import QCoreApplication, QEvent, QMargins, Qt, QTimer
from PySide6.QtPdf import QPdfDocument
from PySide6.QtPdfWidgets import QPdfView
from PySide6.QtWidgets import (
    QFrame,
    QHBoxLayout,
    QLabel,
    QMessageBox,
    QPushButton,
    QSizePolicy,
    QStackedWidget,
    QTextBrowser,
    QVBoxLayout,
    QWidget,
)

from fx.services.docx_html import DocxHtmlPreview
from fx.services.virtual_fs import VirtualFsService
from fx.ui.preview_base_url import WEB_ENGINE_SETHTML_BASE_URL
from fx.ui.signals import AppSignals
from fx.ui.system_open import open_local_default, write_temp_copy
from fx.ui.tabs.preview_toolbar_styles import PRIMARY_OPEN_BUTTON_STYLE
from fx.ui.widgets.busy_indicator import BusyLoadingPanel
from fx.ui.widgets.interactive_pdf_view import InteractivePdfView
from fx.ui.workers.docx2pdf_worker import Docx2PdfWorker

_LOG = logging.getLogger(__name__)


class DocxPreviewTab(QWidget):
    """
    预览 ``.docx``：优先 ``docx2pdf`` 生成临时 PDF，用 ``QPdfView`` 渲染（版式与 Word 打印接近）。

    转换失败时回退 Mammoth → HTML（WebEngine 或 ``QTextBrowser``）。
    （模板变量解析曾由 python-docx 承担，已暂时关闭以降低主线程负载，见 ``_load_template``。）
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
        self._local_docx: Path | None = None
        self._temp_pdf: Path | None = None
        self._converter = DocxHtmlPreview()
        self._signals: AppSignals | None = getattr(parent, "signals", None) if parent else None
        self._variables: list[str] = []

        self._pdf_document: QPdfDocument | None = None
        self._pdf_view: QPdfView | None = None
        self._fallback_browser: QWidget | None = None
        self._preview_mode: str = "pdf"

        self._stack: QStackedWidget | None = None
        self._loading_panel: BusyLoadingPanel | None = None
        self._mode_label: QLabel | None = None
        self._caption: QLabel | None = None
        self._status: QLabel | None = None

        self._docx2pdf_worker: Docx2PdfWorker | None = None
        self._load_seq: int = 0
        self._fallback_docx_path: Path | None = None
        self._fallback_display_name: str = ""
        self._pending_docx_for_pdf: Path | None = None
        self._zoom_percent: int = 100

        self._defer_timer = QTimer(self)
        self._defer_timer.setSingleShot(True)
        self._defer_timer.timeout.connect(self._finalize_pdf_shell)
        # deleteLater 销毁路径通常不会触发 closeEvent；prepare_destroy 依赖此标志做幂等清理。
        self._prepare_destroy_done: bool = False
        self._setup_ui()
        self._status.setText("正在打开预览…")
        self._set_loading_caption(True)
        self._defer_timer.start(0)

    def _setup_ui(self) -> None:
        layout = QVBoxLayout(self)
        layout.setContentsMargins(20, 20, 20, 20)
        layout.setSpacing(8)

        toolbar = QHBoxLayout()
        toolbar.setContentsMargins(0, 0, 0, 0)

        self._mode_label = QLabel("Word → PDF 预览", self)
        self._mode_label.setStyleSheet("color: #757575; font-size: 12px;")
        toolbar.addWidget(self._mode_label)
        toolbar.addStretch()

        self._open_btn = QPushButton("在 Word/WPS 中打开", self)
        self._open_btn.setProperty("primary", True)
        self._open_btn.setStyleSheet(PRIMARY_OPEN_BUTTON_STYLE)
        self._open_btn.setToolTip("导出临时副本后使用系统默认程序打开，并监听保存后同步回工作区")
        self._open_btn.clicked.connect(self._open_in_default_app)
        toolbar.addWidget(self._open_btn)

        toolbar_widget = QWidget(self)
        toolbar_widget.setObjectName("templatePreviewToolbar")
        toolbar_widget.setLayout(toolbar)
        toolbar_widget.setStyleSheet(
            "QWidget#templatePreviewToolbar {"
            " background: #F5F5F5; border-bottom: 1px solid #E0E0E0;"
            " }",
        )
        toolbar_widget.setFixedHeight(36)
        layout.addWidget(toolbar_widget)

        self._status = QLabel("", self)
        self._status.setAlignment(Qt.AlignmentFlag.AlignLeft)
        self._status.setStyleSheet("color: #757575; font-size: 13px; padding: 4px 0;")
        layout.addWidget(self._status)

        self._caption = QLabel("", self)
        self._caption.setWordWrap(True)
        self._caption.setStyleSheet("color: #9E9E9E; font-size: 12px;")
        layout.addWidget(self._caption)

        frame = QFrame(self)
        frame.setObjectName("templatePreviewFrame")
        frame.setStyleSheet(
            "#templatePreviewFrame {"
            " border: 1px solid #E0E0E0; border-radius: 6px;"
            " background: #FFFFFF;"
            " }",
        )
        inner = QVBoxLayout(frame)
        inner.setContentsMargins(0, 0, 0, 0)
        inner.setSpacing(0)

        self._stack = QStackedWidget(frame)
        self._stack.setStyleSheet("background-color: #FFFFFF;")
        self._loading_panel = BusyLoadingPanel(
            self._stack,
            title="正在准备预览",
            subtitle="标签已打开；正在读取文档并转换为 PDF，请稍候。",
            show_bar=True,
        )
        self._stack.addWidget(self._loading_panel)
        inner.addWidget(self._stack)
        layout.addWidget(frame, 1)

    def _set_loading_caption(self, loading: bool) -> None:
        if self._caption is None:
            return
        if loading:
            self._caption.setText(
                "默认使用 docx2pdf 转为 PDF 后预览（需本机 Word，详见日志）。"
                "失败时将尝试 HTML 近似预览。",
            )
            self._caption.setStyleSheet("color: #757575; font-size: 12px;")
        else:
            if self._preview_mode == "pdf":
                self._caption.setText(
                    "下方为转换得到的 PDF 预览。可在 Word 中打开源文件编辑。",
                )
            else:
                self._caption.setText(
                    "PDF 转换不可用，已切换为 HTML 近似预览；建议在 Word 中打开核对版式。",
                )
            self._caption.setStyleSheet("color: #9E9E9E; font-size: 12px;")

    def event(self, event: QEvent) -> bool:  # type: ignore[override]
        """在对象因 ``deleteLater`` 真正析构前停止子线程并丢弃已排队的槽调用，避免崩溃。"""
        if event.type() == QEvent.Type.DeferredDelete:
            self.prepare_destroy()
        return super().event(event)

    def prepare_destroy(self) -> None:
        """
        在 Tab 从 ``QTabWidget`` 移除并 ``deleteLater`` 之前释放资源。

        ``QWidget`` 经 ``deleteLater`` 销毁时通常**不会**触发 ``closeEvent``；若后台
        ``Docx2PdfWorker`` 仍在运行，随父对象析构 ``QThread`` 会导致未定义行为或进程崩溃。
        本方法幂等，可从主窗口关闭 Tab 时显式调用，也可由 ``DeferredDelete`` 事件路径触发。
        """
        if self._prepare_destroy_done:
            return
        self._prepare_destroy_done = True

        if self._defer_timer.isActive():
            self._defer_timer.stop()

        self._load_seq += 1
        self._pending_docx_for_pdf = None

        w = self._docx2pdf_worker
        self._docx2pdf_worker = None
        if w is not None:
            w.blockSignals(True)
            if w.isRunning():
                w.wait(300_000)
            w.setParent(None)
            w.deleteLater()

        QCoreApplication.removePostedEvents(self)

        if self._temp_pdf is not None:
            try:
                self._temp_pdf.unlink(missing_ok=True)
            except OSError:
                pass
            self._temp_pdf = None
        if self._local_docx is not None:
            unreg = getattr(self.window(), "unregister_external_temp_path", None)
            if callable(unreg):
                unreg(self._local_docx)
            if self._local_docx.exists():
                try:
                    self._local_docx.unlink()
                except OSError:
                    pass
            self._local_docx = None

    def _finalize_pdf_shell(self) -> None:
        """创建 PDF 视图骨架；具体加载在 ``_load_template``。"""
        if self._prepare_destroy_done or self._stack is None:
            return
        self._pdf_document = QPdfDocument(self)
        self._pdf_view = InteractivePdfView(self._docx_change_zoom_step, self._stack)
        self._pdf_view.setDocument(self._pdf_document)
        self._pdf_view.setPageMode(QPdfView.PageMode.MultiPage)
        self._pdf_view.setZoomMode(QPdfView.ZoomMode.FitInView)
        self._pdf_view.setPageSpacing(12)
        self._pdf_view.setDocumentMargins(QMargins(12, 12, 12, 12))
        self._pdf_view.setStyleSheet(
            "background-color: #FFFFFF; border: none;",
        )
        self._pdf_view.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Expanding)
        self._pdf_view.setMinimumSize(1, 1)
        self._stack.addWidget(self._pdf_view)
        self._stack.setCurrentIndex(0)
        QTimer.singleShot(0, self._load_template)

    def _materialize_docx(self) -> Path:
        if self._local_docx is not None:
            return self._local_docx
        node = self._vfs.get(self._node_id)
        name = node.name if node else "preview.docx"
        data = self._vfs.read_file_bytes(self._node_id)
        self._local_docx = write_temp_copy(name, data, prefix="fx_docx_")
        return self._local_docx

    def _docx_change_zoom_step(self, step: int) -> None:
        """Ctrl+滚轮：按当前缩放比例附近步进调整。"""
        if self._pdf_view is None:
            return
        cur = int(round(self._pdf_view.zoomFactor() * 100))
        self._zoom_percent = max(25, min(400, cur + step))
        self._pdf_view.setZoomMode(QPdfView.ZoomMode.Custom)
        self._pdf_view.setZoomFactor(self._zoom_percent / 100.0)

    def _emit_status(self, msg: str, timeout_ms: int = 4000) -> None:
        if self._signals is not None:
            self._signals.status_message.emit(msg, timeout_ms)

    def _load_template(self) -> None:
        if self._prepare_destroy_done:
            return
        node = self._vfs.get(self._node_id)
        display_name = node.name if node else "文档"
        self._set_loading_caption(True)
        self._status.setText(f"正在加载「{display_name}」…")

        try:
            docx_path = self._materialize_docx()
        except Exception as e:  # noqa: BLE001
            self._set_loading_caption(False)
            QMessageBox.warning(self, "打开失败", f"无法准备文档文件:\n{e}")
            return

        # 临时关闭模板变量解析：python-docx 整文档加载在主线程会阻塞大文件预览。
        # try:
        #     doc = self._converter.load(docx_path)
        #     self._variables = self._converter.extract_variables(doc)
        # except Exception as e:  # noqa: BLE001
        #     _LOG.warning("模板变量提取失败: %s", e)
        #     self._variables = []
        self._variables = []

        self._fallback_docx_path = docx_path
        self._fallback_display_name = display_name
        self._begin_docx2pdf_worker(docx_path)

        self._status.setText(f"当前文件: {display_name}")

    def _begin_docx2pdf_worker(self, docx_path: Path) -> None:
        """在子线程中执行 docx2pdf，避免阻塞 UI；若已有任务在跑则将本次请求排队。"""
        if self._prepare_destroy_done:
            return
        if self._docx2pdf_worker is not None and self._docx2pdf_worker.isRunning():
            self._pending_docx_for_pdf = docx_path
            self._emit_status("上次 Word 转 PDF 尚未结束，已排队等待…", 3500)
            return

        self._set_loading_caption(True)
        if self._stack is not None and self._loading_panel is not None:
            self._stack.setCurrentWidget(self._loading_panel)

        self._load_seq += 1
        seq = self._load_seq

        fd, tmp = tempfile.mkstemp(prefix="fx_docx_pdf_", suffix=".pdf")
        os.close(fd)
        out_pdf = Path(tmp)

        w = Docx2PdfWorker(docx_path, out_pdf, parent=self)
        self._docx2pdf_worker = w

        def on_progress(_cur: int, _tot: int, msg: str) -> None:
            if seq != self._load_seq:
                return
            self._emit_status(msg, 0)

        w.progress.connect(on_progress)
        w.finished_ok.connect(lambda p, s=seq: self._on_worker_pdf_ready(p, s))
        w.failed.connect(lambda err, s=seq: self._on_worker_pdf_failed(err, s))
        w.finished.connect(self._on_worker_thread_finished)
        w.start()

    def _on_worker_pdf_ready(self, pdf_path_str: str, seq: int) -> None:
        if self._prepare_destroy_done:
            p = Path(pdf_path_str)
            try:
                p.unlink(missing_ok=True)
            except OSError:
                pass
            return
        p = Path(pdf_path_str)
        if seq != self._load_seq:
            try:
                p.unlink(missing_ok=True)
            except OSError:
                pass
            return

        if self._pdf_document is None or self._pdf_view is None or self._stack is None:
            try:
                p.unlink(missing_ok=True)
            except OSError:
                pass
            return

        err = self._pdf_document.load(str(p))
        if err != QPdfDocument.Error.None_:
            _LOG.warning("QPdfDocument.load 失败: %s", err)
            try:
                p.unlink(missing_ok=True)
            except OSError:
                pass
            docx_p = self._fallback_docx_path
            disp = self._fallback_display_name
            if docx_p is not None:
                self._fallback_html_preview(docx_p, disp)
            else:
                self._set_loading_caption(False)
            return

        if self._temp_pdf is not None and self._temp_pdf != p:
            try:
                self._temp_pdf.unlink(missing_ok=True)
            except OSError:
                pass
        self._temp_pdf = p

        self._preview_mode = "pdf"
        self._mode_label.setText("Word → PDF 预览")
        self._stack.setCurrentWidget(self._pdf_view)
        self._set_loading_caption(False)
        self._emit_status("模板信息已加载")
        if self._pdf_view is not None:
            self._zoom_percent = max(25, min(400, int(round(self._pdf_view.zoomFactor() * 100))))

        disp = self._fallback_display_name or "文档"
        self._apply_variable_status_line(disp)

    def _apply_variable_status_line(self, display_name: str) -> None:
        if self._variables:
            shown = ", ".join(self._variables[:20])
            suffix = " …" if len(self._variables) > 20 else ""
            self._status.setText(
                f"当前文件: {display_name} · 模板变量 ({len(self._variables)}): {shown}{suffix}",
            )
        else:
            self._status.setText(f"当前文件: {display_name}")

    def _on_worker_pdf_failed(self, err: str, seq: int) -> None:
        if self._prepare_destroy_done:
            return
        if seq != self._load_seq:
            return
        _LOG.warning("docx2pdf 转换失败，尝试 HTML 回退: %s", err)
        docx_p = self._fallback_docx_path
        disp = self._fallback_display_name
        if docx_p is None:
            self._set_loading_caption(False)
            return
        self._fallback_html_preview(docx_p, disp)

    def _on_worker_thread_finished(self) -> None:
        if self._prepare_destroy_done:
            return
        self._docx2pdf_worker = None
        pending = self._pending_docx_for_pdf
        self._pending_docx_for_pdf = None
        if pending is not None:
            QTimer.singleShot(0, lambda: self._begin_docx2pdf_worker(pending))

    def _fallback_html_preview(self, docx_path: Path, display_name: str) -> None:
        """Mammoth → WebEngine / QTextBrowser。"""
        try:
            html = self._converter.to_preview_html(docx_path)
        except Exception as e:  # noqa: BLE001
            QMessageBox.warning(self, "预览失败", f"无法生成预览:\n{e}")
            self._set_loading_caption(False)
            return

        self._preview_mode = "html"
        self._mode_label.setText("HTML 近似预览（回退）")

        if self._fallback_browser is None and self._stack is not None:
            try:
                from PySide6.QtWebEngineWidgets import QWebEngineView

                w = QWebEngineView(self._stack)
                self._fallback_browser = w
                self._stack.addWidget(w)
            except (ImportError, OSError):
                tb = QTextBrowser(self._stack)
                tb.setReadOnly(True)
                tb.setOpenExternalLinks(False)
                tb.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
                self._fallback_browser = tb

        if isinstance(self._fallback_browser, QTextBrowser):
            self._fallback_browser.setHtml(html)
        else:
            self._fallback_browser.setHtml(html, WEB_ENGINE_SETHTML_BASE_URL)

        if self._stack is not None:
            self._stack.setCurrentWidget(self._fallback_browser)
        self._set_loading_caption(False)
        self._emit_status("已使用 HTML 回退预览")
        self._apply_variable_status_line(display_name)

    def reload_from_vfs(self, *, source_path: Path | None = None) -> None:
        if self._prepare_destroy_done:
            return
        try:
            data = self._vfs.read_file_bytes(self._node_id)
        except Exception as e:  # noqa: BLE001
            QMessageBox.warning(self, "刷新失败", f"无法读取工作区文件:\n{e}")
            return
        self._local_docx = None
        if self._temp_pdf is not None:
            try:
                self._temp_pdf.unlink(missing_ok=True)
            except OSError:
                pass
            self._temp_pdf = None

        tmp_target = write_temp_copy(
            self._vfs.get(self._node_id).name if self._vfs.get(self._node_id) else "preview.docx",
            data,
            prefix="fx_docx_",
        )
        self._local_docx = tmp_target

        self._set_loading_caption(True)
        self._status.setText("正在刷新预览…")
        if self._stack is not None and self._loading_panel is not None:
            self._stack.setCurrentWidget(self._loading_panel)
        QTimer.singleShot(0, self._load_template)
        self._emit_status("已从外部编辑更新预览", 3500)

    def _open_in_default_app(self) -> None:
        node = self._vfs.get(self._node_id)
        name = node.name if node else "preview.docx"
        tmp: Path | None = None
        try:
            data = self._vfs.read_file_bytes(self._node_id)
            tmp = write_temp_copy(name, data)
            open_local_default(tmp)
            reg = getattr(self.window(), "register_external_temp_open", None)
            if callable(reg):
                reg(self._node_id, tmp)
            self._emit_status(f"已在系统默认应用中打开: {name}")
        except Exception as e:  # noqa: BLE001
            if tmp is not None:
                try:
                    tmp.unlink()
                except OSError:
                    pass
            QMessageBox.warning(self, "打开失败", f"无法调用系统默认应用打开文件:\n{e}")

    @property
    def variables(self) -> list[str]:
        return self._variables

    def closeEvent(self, event) -> None:  # type: ignore[override]
        self.prepare_destroy()
        super().closeEvent(event)
