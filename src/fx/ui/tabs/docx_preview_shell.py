"""Word 预览 Tab 的控件搭建：整个页签只放网页预览区。

页签标题已经显示文件名，工具条、状态行、说明行都不再占用预览空间；
「在 Word/WPS 中打开」由文件菜单和目录树右键提供。
"""

from __future__ import annotations

from dataclasses import dataclass

from PySide6.QtWidgets import QVBoxLayout, QWidget

__all__ = [
    "DocxPreviewShell",
    "build_docx_preview_shell",
]


@dataclass(frozen=True, slots=True)
class DocxPreviewShell:
    """搭建完成的控件集合。"""

    #: 网页预览的承载区。``QWebView`` 创建后直接放进这里，始终可见。
    view_host: QWidget


def build_docx_preview_shell(tab: QWidget) -> DocxPreviewShell:
    """在页签里铺满一块网页承载区，不留额外边距。"""
    layout = QVBoxLayout(tab)
    layout.setContentsMargins(0, 0, 0, 0)
    layout.setSpacing(0)

    view_host = QWidget(tab)
    view_host.setObjectName("docxPreviewViewHost")
    view_host.setStyleSheet("background-color: #FFFFFF;")
    host_layout = QVBoxLayout(view_host)
    host_layout.setContentsMargins(0, 0, 0, 0)
    host_layout.setSpacing(0)
    layout.addWidget(view_host, 1)

    return DocxPreviewShell(view_host=view_host)
