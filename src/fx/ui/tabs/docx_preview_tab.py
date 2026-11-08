"""Word 预览 Tab：``docx2pdf`` 转 PDF 后复用 :class:`~fx.ui.widgets.pdf_viewer_panel.PdfViewerPanel`；失败时回退 HTML。"""

from __future__ import annotations

import logging
from pathlib import Path

from PySide6.QtCore import QCoreApplication, QEvent, QTimer
from PySide6.QtPdf import QPdfDocument
from PySide6.QtWidgets import QLabel, QMessageBox, QStackedWidget, QWidget

from fx.services.docx_html import DocxHtmlPreview
from fx.services.virtual_fs import VirtualFsService
from fx.services.external_edit import ExternalEditCommit
from fx.ui.external_edit_client import ExternalEditClient
from fx.ui.host_shell import HostShell
from fx.ui.signals import AppSignals
from fx.ui.system_open import write_temp_copy
from fx.ui.tabs.docx_pdf_conversion import DocxPdfConversion
from fx.ui.tabs.docx_preview_shell import (
    DocxPreviewShell,
    apply_preview_caption,
    build_docx_preview_shell,
    ensure_html_fallback_view,
    set_html_fallback_html,
)
from fx.ui.widgets.busy_indicator import BusyLoadingPanel
from fx.ui.widgets.pdf_viewer_panel import PdfViewerPanel

_LOG = logging.getLogger(__name__)


def _discard_temp_pdf(path: Path) -> None:
    try:
        path.unlink(missing_ok=True)
    except OSError:
        pass


class DocxPreviewTab(QWidget):
    """
    预览 ``.docx``：``docx2pdf`` 生成临时 PDF 后由与 PDF 预览相同的 :class:`~fx.ui.widgets.pdf_viewer_panel.PdfViewerPanel`
    展示（翻页、缩放、适合宽度等）。转换失败时回退 Mammoth → HTML。
    （模板变量解析曾由 python-docx 承担，已暂时关闭以降低主线程负载，见 ``_load_template``。）
    """

    def __init__(
        self,
        node_id: str,
        vfs: VirtualFsService,
        host: HostShell,
    ) -> None:
        super().__init__(None)
        self._node_id = node_id
        self._vfs = vfs
        self._host = host
        self._local_docx: Path | None = None
        self._temp_pdf: Path | None = None
        self._converter = DocxHtmlPreview()
        self._signals: AppSignals = host.signals
        self._variables: list[str] = []

        self._pdf_panel: PdfViewerPanel | None = None
        self._fallback_browser: QWidget | None = None
        self._preview_mode: str = "pdf"

        self._stack: QStackedWidget | None = None
        self._loading_panel: BusyLoadingPanel | None = None
        self._caption: QLabel | None = None
        self._status: QLabel | None = None

        self._fallback_docx_path: Path | None = None
        self._fallback_display_name: str = ""
        self._external_reload_seq = 0
        self._external_generation = 0
        self._active_external_generation: int | None = None

        self._defer_timer = QTimer(self)
        self._defer_timer.setSingleShot(True)
        self._defer_timer.timeout.connect(self._finalize_pdf_shell)
        # deleteLater 销毁路径通常不会触发 closeEvent；prepare_destroy 依赖此标志做幂等清理。
        self._prepare_destroy_done: bool = False
        self._conversion = DocxPdfConversion(self)
        self._setup_ui()
        self._status.setText("正在打开预览…")
        self._set_loading_caption(True)
        self._defer_timer.start(0)
        self._external_edit_client = ExternalEditClient(
            host.external_edits,
            self._node_id,
            self.apply_external_commit,
            self,
            signals=self._signals,
            reload_from_vfs=self.reload_from_vfs,
        )

    def _setup_ui(self) -> None:
        shell: DocxPreviewShell = build_docx_preview_shell(
            self,
            open_in_default_app=self._open_in_default_app,
        )
        self._open_btn = shell.open_btn
        self._status = shell.status
        self._caption = shell.caption
        self._stack = shell.stack
        self._loading_panel = shell.loading_panel

    def _set_loading_caption(self, loading: bool) -> None:
        if self._caption is None:
            return
        apply_preview_caption(self._caption, loading=loading, preview_mode=self._preview_mode)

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

        self._conversion.shutdown()

        QCoreApplication.removePostedEvents(self)

        if self._temp_pdf is not None:
            _discard_temp_pdf(self._temp_pdf)
            self._temp_pdf = None
        if self._local_docx is not None:
            self._host.unregister_external_temp_path(self._local_docx)
            if self._local_docx.exists():
                try:
                    self._local_docx.unlink()
                except OSError:
                    pass
            self._local_docx = None

    def _finalize_pdf_shell(self) -> None:
        """创建与 PDF 预览共用的工具条面板；具体加载在 ``_load_template``。"""
        if self._prepare_destroy_done or self._stack is None:
            return
        self._pdf_panel = PdfViewerPanel(
            self._stack,
            mode_label="Word → PDF 预览",
            show_open_external=False,
        )
        self._stack.addWidget(self._pdf_panel)
        QTimer.singleShot(0, self._load_template)

    def _materialize_docx(self) -> Path:
        if self._local_docx is not None:
            return self._local_docx
        node = self._vfs.get(self._node_id)
        name = node.name if node else "preview.docx"
        data = self._vfs.read_file_bytes(self._node_id)
        self._local_docx = write_temp_copy(name, data, prefix="fx_docx_")
        return self._local_docx

    def _emit_status(self, msg: str, timeout_ms: int = 4000) -> None:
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
        self._conversion.start(docx_path)

        self._status.setText(f"当前文件: {display_name}")

    # -- docx2pdf 编排宿主接口 --

    def conversion_parent(self) -> QWidget:
        return self

    def show_converting(self) -> None:
        self._set_loading_caption(True)
        if self._stack is not None and self._loading_panel is not None:
            self._stack.setCurrentWidget(self._loading_panel)

    def emit_status(self, message: str, timeout_ms: int) -> None:
        self._emit_status(message, timeout_ms)

    def active_external_generation(self) -> int | None:
        return self._active_external_generation

    def accepts_external_generation(self, generation: int | None) -> bool:
        return self._accepts_external_generation(generation)

    def on_progress(self, message: str) -> None:
        self._emit_status(message, 0)

    def on_pdf_ready(self, pdf_path: Path, external_generation: int | None) -> None:
        self._show_converted_pdf(pdf_path, external_generation)

    def on_pdf_failed(self, error: str) -> None:
        self._handle_pdf_failure(error)

    def rerun_conversion(self) -> None:
        self._load_template()

    def _show_converted_pdf(self, pdf_path: Path, external_generation: int | None) -> None:
        if self._prepare_destroy_done:
            _discard_temp_pdf(pdf_path)
            return
        if not self._accepts_external_generation(external_generation):
            _discard_temp_pdf(pdf_path)
            return

        if self._pdf_panel is None or self._stack is None:
            _discard_temp_pdf(pdf_path)
            return

        err = self._pdf_panel.load_pdf(pdf_path)
        if err != QPdfDocument.Error.None_:
            _LOG.warning("QPdfDocument.load 失败: %s", err)
            _discard_temp_pdf(pdf_path)
            docx_p = self._fallback_docx_path
            disp = self._fallback_display_name
            if docx_p is not None:
                self._fallback_html_preview(docx_p, disp)
            else:
                self._set_loading_caption(False)
            return

        if self._temp_pdf is not None and self._temp_pdf != pdf_path:
            _discard_temp_pdf(self._temp_pdf)
        self._temp_pdf = pdf_path

        self._preview_mode = "pdf"
        self._pdf_panel.set_mode_label("Word → PDF 预览")
        self._stack.setCurrentWidget(self._pdf_panel)
        self._set_loading_caption(False)
        self._emit_status("Word 文档已转为 PDF 预览")

        disp = self._fallback_display_name or "文档"
        total = self._pdf_panel.document().pageCount()
        self._pdf_panel.set_status_text(f"当前文件: {disp}，共 {total} 页（由 Word 转换）")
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

    def _handle_pdf_failure(self, error: str) -> None:
        if self._prepare_destroy_done:
            return
        _LOG.warning("docx2pdf 转换失败，尝试 HTML 回退: %s", error)
        docx_p = self._fallback_docx_path
        disp = self._fallback_display_name
        if docx_p is None:
            self._set_loading_caption(False)
            return
        self._fallback_html_preview(docx_p, disp)

    def _fallback_html_preview(self, docx_path: Path, display_name: str) -> None:
        """Mammoth → WebEngine / QTextBrowser。"""
        try:
            html = self._converter.to_preview_html(docx_path)
        except Exception as e:  # noqa: BLE001
            QMessageBox.warning(self, "预览失败", f"无法生成预览:\n{e}")
            self._set_loading_caption(False)
            return

        self._preview_mode = "html"

        if self._fallback_browser is None and self._stack is not None:
            browser = ensure_html_fallback_view(self._stack)
            self._fallback_browser = browser
            self._stack.addWidget(browser)

        set_html_fallback_html(self._fallback_browser, html)

        if self._stack is not None:
            self._stack.setCurrentWidget(self._fallback_browser)
        self._set_loading_caption(False)
        self._emit_status("已使用 HTML 回退预览")
        self._apply_variable_status_line(display_name)

    def _accepts_external_generation(self, generation: int | None) -> bool:
        """外部保存触发的转换，只有仍是服务里的当前代次才显示。"""
        if generation is None:
            return True
        return bool(self._host.external_edits.is_current(self._node_id, generation))

    def apply_external_commit(self, commit: ExternalEditCommit) -> None:
        """用已提交的外部保存重建 Word 预览。"""
        if self._prepare_destroy_done or commit.generation < self._external_generation:
            return
        self._external_generation = commit.generation
        self._show_docx_bytes(commit.data, external_generation=commit.generation)

    def reload_from_vfs(self, *, source_path: Path | None = None) -> None:
        del source_path
        if self._prepare_destroy_done:
            return
        try:
            data = self._vfs.read_file_bytes(self._node_id)
        except Exception as e:  # noqa: BLE001
            QMessageBox.warning(self, "刷新失败", f"无法读取工作区文件:\n{e}")
            return
        self._show_docx_bytes(data, external_generation=None)

    def _show_docx_bytes(self, data: bytes, *, external_generation: int | None) -> None:
        """用给定字节重建预览。``external_generation`` 来自外部编辑服务。"""
        self._local_docx = None
        if self._temp_pdf is not None:
            _discard_temp_pdf(self._temp_pdf)
            self._temp_pdf = None

        node = self._vfs.get(self._node_id)
        self._local_docx = write_temp_copy(
            node.name if node is not None else "preview.docx",
            data,
            prefix="fx_docx_",
        )
        self._active_external_generation = external_generation
        self._conversion.invalidate()
        self._external_reload_seq += 1
        token = self._external_reload_seq
        showing_pdf = (
            self._stack is not None
            and self._pdf_panel is not None
            and self._stack.currentWidget() is self._pdf_panel
        )
        self._set_loading_caption(True)
        self._status.setText("正在刷新预览…")
        if not showing_pdf and self._stack is not None and self._loading_panel is not None:
            self._stack.setCurrentWidget(self._loading_panel)
        QTimer.singleShot(0, lambda generation=token: self._run_external_reload(generation))
        self._emit_status("已从外部编辑更新预览", 3500)

    def _run_external_reload(self, generation: int) -> None:
        """只执行最新一次外部保存触发的预览重建。更早排上的转换直接丢掉。"""
        if generation != self._external_reload_seq or self._prepare_destroy_done:
            return
        self._load_template()

    def _open_in_default_app(self) -> None:
        node = self._vfs.get(self._node_id)
        name = node.name if node else "preview.docx"
        self._host.open_node_with_system_default(self._node_id, filename=name, prefix="fx_docx_")

    @property
    def variables(self) -> list[str]:
        return self._variables

    def closeEvent(self, event) -> None:  # type: ignore[override]
        self.prepare_destroy()
        super().closeEvent(event)
