"""Word 预览 Tab 的控件搭建：工具条、状态行、说明行与预览承载区。

搭建过程只依赖传入的父控件与一个「在 Word/WPS 中打开」回调；说明文案随加载状态变化，
统一由 :func:`apply_preview_caption` 写入。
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
    QVBoxLayout,
    QWidget,
)

from fx.ui.tabs.preview_toolbar_styles import PRIMARY_OPEN_BUTTON_STYLE
from fx.ui.widgets.busy_indicator import BusyLoadingPanel

__all__ = [
    "DocxPreviewShell",
    "apply_preview_caption",
    "build_docx_preview_shell",
]

_CAPTION_LOADING_QSS = "color: #757575; font-size: 12px;"
_CAPTION_IDLE_QSS = "color: #9E9E9E; font-size: 12px;"
_LOADING_CAPTION = "正在用内置预览渲染 Word 文档。版式为近似效果，核对正式排版请在 Word/WPS 中打开。"
_READY_CAPTION = "下方为内置近似预览。也可在 Word/WPS 中打开源文件编辑，保存后会同步回工作区。"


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
        subtitle="标签已打开；正在读取文档并渲染预览，请稍候。",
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
    """把说明行切到加载中文案或预览完成文案。"""
    del preview_mode
    if loading:
        caption.setText(_LOADING_CAPTION)
        caption.setStyleSheet(_CAPTION_LOADING_QSS)
        return
    caption.setText(_READY_CAPTION)
    caption.setStyleSheet(_CAPTION_IDLE_QSS)
