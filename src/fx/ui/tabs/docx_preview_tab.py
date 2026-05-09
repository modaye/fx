"""Word 预览 Tab：对齐 py-tplx ``TemplatePreviewTab``（WebEngine + 工具条与说明文案）。"""

from __future__ import annotations

import logging
from pathlib import Path

from PySide6.QtCore import Qt, QTimer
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

_LOG = logging.getLogger(__name__)


def _can_use_qt_web_engine() -> bool:
    """
    探测本机是否可加载 QtWebEngineWidgets（不含实例化）。

    用于决定是否走「延后一帧再创建 QWebEngineView」路径，以减轻对主窗口首帧合成的冲击。
    """
    try:
        __import__("PySide6.QtWebEngineWidgets", fromlist=["QWebEngineView"])
    except (ImportError, OSError):
        return False
    return True


def _build_preview_widget(parent: QWidget | None) -> tuple[QWidget, str]:
    """py-tplx ``template_editor_tab._build_preview_view``：WebEngine 优先，否则 QTextBrowser。"""
    try:
        from PySide6.QtWebEngineWidgets import QWebEngineView

        w = QWebEngineView(parent)
        w.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Expanding)
        w.setMinimumSize(1, 1)
        return w, "web"
    except (ImportError, OSError) as e:
        _LOG.warning("QtWebEngine 不可用，回退 QTextBrowser: %s", e)
        w = QTextBrowser(parent)
        w.setReadOnly(True)
        w.setOpenExternalLinks(False)
        w.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        return w, "textbrowser"


def _same_path(a: Path, b: Path) -> bool:
    """比较两个路径是否指向同一临时文件，兼容文件已被外部程序占用的情况。"""
    try:
        return a.resolve() == b.resolve()
    except OSError:
        return a == b


class DocxPreviewTab(QWidget):
    """
    使用 :class:`~fx.services.docx_html.DocxHtmlPreview`（Mammoth 转 HTML + python-docx 提取变量），
    布局与文案对齐 ``py_tplx.ui.tabs.template_editor_tab.TemplatePreviewTab``。

    在可用 WebEngine 时，将 ``QWebEngineView`` 的创建推迟到当前 Tab 进入事件循环
    后的首帧（``QTimer.singleShot(0)``），避免在 ``__init__`` 同步路径上立刻向主窗口
    挂接 Chromium 子表面而引发整窗闪烁。**始终在 GUI 线程执行**，不使用工作线程。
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
        self._converter = DocxHtmlPreview()
        self._signals: AppSignals | None = getattr(parent, "signals", None) if parent else None
        self._variables: list[str] = []
        self._preview_widget: QWidget | None = None
        self._preview_mode: str = "textbrowser"
        self._stack: QStackedWidget | None = None
        self._mode_label: QLabel | None = None

        self._defer_web_engine = _can_use_qt_web_engine()
        if not self._defer_web_engine:
            self._preview_widget, self._preview_mode = _build_preview_widget(self)

        self._defer_timer = QTimer(self)
        self._defer_timer.setSingleShot(True)
        self._defer_timer.timeout.connect(self._finalize_web_preview_widget)

        self._setup_ui()

        if self._defer_web_engine:
            self.setUpdatesEnabled(False)
            self._defer_timer.start(0)
        else:
            self._load_template()

    def _finalize_web_preview_widget(self) -> None:
        """在 Tab 已布局后的下一时刻再创建 WebEngine，缩小对宿主窗口的合成抖动。"""
        if self._preview_widget is not None:
            return
        try:
            self._preview_widget, self._preview_mode = _build_preview_widget(self)
            if self._stack is None:
                return
            self._preview_widget.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Expanding)
            self._preview_widget.setMinimumSize(1, 1)
            self._stack.addWidget(self._preview_widget)
            self._stack.setCurrentWidget(self._preview_widget)
            if self._mode_label is not None:
                self._mode_label.setText(
                    "Chromium 预览" if self._preview_mode == "web" else "Mammoth HTML 预览",
                )
            self._load_template()
        finally:
            self.setUpdatesEnabled(True)

    def _materialize(self) -> Path:
        if self._local_path is not None:
            return self._local_path
        node = self._vfs.get(self._node_id)
        name = node.name if node else "preview.docx"
        data = self._vfs.read_file_bytes(self._node_id)
        self._local_path = write_temp_copy(name, data, prefix="fx_docx_")
        return self._local_path

    def _emit_status(self, msg: str, timeout_ms: int = 4000) -> None:
        if self._signals is not None:
            self._signals.status_message.emit(msg, timeout_ms)

    def _setup_ui(self) -> None:
        layout = QVBoxLayout(self)
        layout.setContentsMargins(20, 20, 20, 20)
        layout.setSpacing(8)

        toolbar = QHBoxLayout()
        toolbar.setContentsMargins(0, 0, 0, 0)

        if self._defer_web_engine:
            mode_caption = "Chromium 预览（就绪中…）"
        else:
            mode_caption = "Chromium 预览" if self._preview_mode == "web" else "Mammoth HTML 预览"
        self._mode_label = QLabel(mode_caption, self)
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

        self._caption = QLabel(
            "下方通过 Mammoth 将 .docx 转为 HTML 预览，与 Word 原始显示仍可能略有差异；"
            "可点击上方按钮在 Word/WPS 中打开原文件。",
            self,
        )
        self._caption.setWordWrap(True)
        self._caption.setStyleSheet("color: #9E9E9E; font-size: 12px;")
        layout.addWidget(self._caption)

        frame = QFrame(self)
        frame.setObjectName("templatePreviewFrame")
        frame.setStyleSheet(
            "#templatePreviewFrame {"
            " border: 1px solid #E0E0E0; border-radius: 6px;"
            " background: #E0E0E0;"
            " }",
        )
        inner = QVBoxLayout(frame)
        inner.setContentsMargins(0, 0, 0, 0)
        inner.setSpacing(0)
        if self._defer_web_engine:
            self._stack = QStackedWidget(frame)
            ph = QWidget(self._stack)
            pv = QVBoxLayout(ph)
            pv.setContentsMargins(16, 16, 16, 16)
            pv.addStretch()
            lbl = QLabel("正在准备 Web 预览引擎…", ph)
            lbl.setAlignment(Qt.AlignmentFlag.AlignCenter)
            lbl.setStyleSheet("color: #757575; font-size: 14px;")
            lbl.setWordWrap(True)
            pv.addWidget(lbl)
            pv.addStretch()
            self._stack.addWidget(ph)
            inner.addWidget(self._stack)
        else:
            inner.addWidget(self._preview_widget)  # type: ignore[arg-type]
        layout.addWidget(frame, 1)

    def _set_preview_html(self, html: str) -> None:
        if self._preview_widget is None:
            return
        if self._preview_mode == "web":
            self._preview_widget.setHtml(html, WEB_ENGINE_SETHTML_BASE_URL)
        else:
            self._preview_widget.setHtml(html)

    def _load_template(self) -> None:
        if self._preview_widget is None:
            return
        node = self._vfs.get(self._node_id)
        display_name = node.name if node else "文档"
        try:
            path = self._materialize()
        except Exception as e:  # noqa: BLE001
            QMessageBox.warning(self, "打开失败", f"无法准备文档文件:\n{e}")
            return

        self._status.setText(f"当前文件: {display_name}")
        self._emit_status("模板信息已加载")
        try:
            doc = self._converter.load(path)
            self._variables = self._converter.extract_variables(doc)
            html = self._converter.to_preview_html(path)
            self._set_preview_html(html)
            if self._variables:
                shown = ", ".join(self._variables[:20])
                suffix = " …" if len(self._variables) > 20 else ""
                self._status.setText(
                    f"当前文件: {display_name} · 模板变量 ({len(self._variables)}): {shown}{suffix}",
                )
        except Exception as e:  # noqa: BLE001
            self._variables = []
            QMessageBox.warning(self, "转换失败", f"无法生成为 HTML 预览:\n{e}")

    def reload_from_vfs(self, *, source_path: Path | None = None) -> None:
        """VFS 已由外部保存同步后，更新临时文件并刷新 HTML 预览。"""
        if self._preview_widget is None:
            return
        try:
            data = self._vfs.read_file_bytes(self._node_id)
        except Exception as e:  # noqa: BLE001
            QMessageBox.warning(self, "刷新失败", f"无法读取工作区文件:\n{e}")
            return
        if self._local_path is not None and self._local_path.exists():
            should_write_temp = source_path is None or not _same_path(self._local_path, source_path)
            if should_write_temp:
                try:
                    self._local_path.write_bytes(data)
                except OSError as e:
                    _LOG.warning("无法更新 Word 预览临时文件，改用新临时副本: %s", e)
                    self._local_path = None
        self._load_template()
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
            QMessageBox.warning(
                self,
                "打开失败",
                f"无法调用系统默认应用打开文件:\n{e}",
            )

    @property
    def variables(self) -> list[str]:
        """检测到的 ``{{ var }}`` 变量名（与 py-tplx ``TemplatePreviewTab.variables`` 一致）。"""
        return self._variables

    def closeEvent(self, event) -> None:  # type: ignore[override]
        if self._defer_timer.isActive():
            self._defer_timer.stop()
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


__all__ = ["DocxPreviewTab"]
