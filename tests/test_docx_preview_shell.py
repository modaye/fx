"""Word 预览页控件搭建：页签里只有网页承载区。

控件构造集中在 :mod:`fx.ui.tabs.docx_preview_shell`，这里直接验证构建结果，
不启动 QWebView 渲染，也不依赖工作区。
"""

from __future__ import annotations

from PySide6.QtWidgets import (
    QLabel,
    QProgressBar,
    QPushButton,
    QStackedWidget,
    QWidget,
)

from fx.ui.tabs import docx_preview_shell
from fx.ui.tabs.docx_preview_shell import build_docx_preview_shell


def _build(qtbot):  # noqa: ANN001, ANN202
    tab = QWidget()
    qtbot.addWidget(tab)
    shell = build_docx_preview_shell(tab)
    return tab, shell


def test_shell_fills_tab_with_view_host(qtbot) -> None:  # noqa: ANN001
    tab, shell = _build(qtbot)

    layout = tab.layout()
    assert layout is not None
    margins = layout.contentsMargins()
    assert (margins.left(), margins.top(), margins.right(), margins.bottom()) == (0, 0, 0, 0)
    assert shell.view_host.objectName() == "docxPreviewViewHost"
    assert shell.view_host.parentWidget() is tab
    assert shell.view_host.layout() is not None
    assert layout.indexOf(shell.view_host) == 0


def test_shell_has_no_toolbar_status_or_progress(qtbot) -> None:  # noqa: ANN001
    """预览区不再放按钮、状态文字、进度条或堆叠遮挡页。"""
    tab, _shell = _build(qtbot)

    assert tab.findChildren(QPushButton) == []
    assert tab.findChildren(QLabel) == []
    assert tab.findChildren(QProgressBar) == []
    assert tab.findChildren(QStackedWidget) == []


def test_shell_no_longer_exposes_caption_or_fallback_helpers() -> None:
    assert not hasattr(docx_preview_shell, "apply_preview_caption")
    assert not hasattr(docx_preview_shell, "ensure_html_fallback_view")
    assert not hasattr(docx_preview_shell, "set_html_fallback_html")
