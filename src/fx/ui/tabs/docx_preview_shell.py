"""Word 预览 Tab 的控件搭建：工具条、状态行、说明行与 PDF/HTML 承载区。

搭建过程只依赖传入的父控件与一个「在 Word/WPS 中打开」回调；说明文案随加载状态与
实际预览模式变化，统一由 :func:`apply_preview_caption` 写入，HTML 回退控件由
:func:`ensure_html_fallback_view` 按可用性挑选实现。
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass

from PySide6.QtCore import Qt
from PySide6.QtWidgets import (
    QFrame,
    QHBoxLayout,
    QLabel,
    QPushButton,
    QStackedWidget,
    QTextBrowser,
    QVBoxLayout,
    QWidget,
)

from fx.ui.preview_base_url import WEB_ENGINE_SETHTML_BASE_URL
from fx.ui.tabs.preview_toolbar_styles import PRIMARY_OPEN_BUTTON_STYLE
from fx.ui.widgets.busy_indicator import BusyLoadingPanel

__all__ = [
    "DocxPreviewShell",
    "apply_preview_caption",
    "build_docx_preview_shell",
    "ensure_html_fallback_view",
    "set_html_fallback_html",
]

_CAPTION_LOADING_QSS = "color: #757575; font-size: 12px;"
_CAPTION_IDLE_QSS = "color: #9E9E9E; font-size: 12px;"


@dataclass(frozen=True, slots=True)
class DocxPreviewShell:
    """搭建完成的控件集合（名称与 Tab 上的属性一一对应）。"""

    open_btn: QPushButton
    status: QLabel
    caption: QLabel
    stack: QStackedWidget
    loading_panel: BusyLoadingPanel


def build_docx_preview_shell(
    tab: QWidget,
    *,
    open_in_default_app: Callable[[], None],
) -> DocxPreviewShell:
    """按既定层级搭建 Word 预览页，并把「在 Word/WPS 中打开」接到给定回调。"""
    layout = QVBoxLayout(tab)
    layout.setContentsMargins(20, 20, 20, 20)
    layout.setSpacing(8)

    toolbar = QHBoxLayout()
    toolbar.setContentsMargins(0, 0, 0, 0)
    toolbar.addStretch()

    open_btn = QPushButton("在 Word/WPS 中打开", tab)
    open_btn.setProperty("primary", True)
    open_btn.setStyleSheet(PRIMARY_OPEN_BUTTON_STYLE)
    open_btn.setToolTip("导出临时副本后使用系统默认程序打开，并监听保存后同步回工作区")
    open_btn.clicked.connect(open_in_default_app)
    toolbar.addWidget(open_btn)

    toolbar_widget = QWidget(tab)
    toolbar_widget.setObjectName("templatePreviewToolbar")
    toolbar_widget.setLayout(toolbar)
    toolbar_widget.setStyleSheet(
        "QWidget#templatePreviewToolbar {"
        " background: #F5F5F5; border-bottom: 1px solid #E0E0E0;"
        " }",
    )
    toolbar_widget.setFixedHeight(36)
    layout.addWidget(toolbar_widget)

    status = QLabel("", tab)
    status.setAlignment(Qt.AlignmentFlag.AlignLeft)
    status.setStyleSheet("color: #757575; font-size: 13px; padding: 4px 0;")
    layout.addWidget(status)

    caption = QLabel("", tab)
    caption.setWordWrap(True)
    caption.setStyleSheet(_CAPTION_IDLE_QSS)
    layout.addWidget(caption)

    frame = QFrame(tab)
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

    stack = QStackedWidget(frame)
    stack.setStyleSheet("background-color: #FFFFFF;")
    loading_panel = BusyLoadingPanel(
        stack,
        title="正在准备预览",
        subtitle="标签已打开；正在读取文档并转换为 PDF，请稍候。",
        show_bar=True,
    )
    stack.addWidget(loading_panel)
    inner.addWidget(stack)
    layout.addWidget(frame, 1)

    return DocxPreviewShell(
        open_btn=open_btn,
        status=status,
        caption=caption,
        stack=stack,
        loading_panel=loading_panel,
    )


def apply_preview_caption(caption: QLabel, *, loading: bool, preview_mode: str) -> None:
    """把说明行切到加载中文案或当前预览模式对应的完成文案。"""
    if loading:
        caption.setText(
            "默认使用 docx2pdf 转为 PDF 后预览（需本机 Word，详见日志）。"
            "失败时将尝试 HTML 近似预览。",
        )
        caption.setStyleSheet(_CAPTION_LOADING_QSS)
        return
    if preview_mode == "pdf":
        caption.setText(
            "下方为转换得到的 PDF，可使用与 PDF 预览相同的翻页、缩放与适配工具条；"
            "也可在 Word/WPS 中打开源文件编辑。",
        )
    else:
        caption.setText(
            "PDF 转换不可用，已切换为 HTML 近似预览；建议在 Word 中打开核对版式。",
        )
    caption.setStyleSheet(_CAPTION_IDLE_QSS)


def ensure_html_fallback_view(stack: QStackedWidget) -> QWidget:
    """优先创建 WebEngine 视图，不可用时退回 ``QTextBrowser``。"""
    try:
        from PySide6.QtWebEngineWidgets import QWebEngineView

        return QWebEngineView(stack)
    except (ImportError, OSError):
        browser = QTextBrowser(stack)
        browser.setReadOnly(True)
        browser.setOpenExternalLinks(False)
        browser.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        return browser


def set_html_fallback_html(browser: QWidget, html: str) -> None:
    """按回退控件类型写入 HTML：WebEngine 需要显式 base URL，``QTextBrowser`` 不需要。"""
    if isinstance(browser, QTextBrowser):
        browser.setHtml(html)
    else:
        browser.setHtml(html, WEB_ENGINE_SETHTML_BASE_URL)
