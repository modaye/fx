"""Word 预览页控件搭建：层级、说明文案与 HTML 回退控件。

控件构造与文案写入都集中在 :mod:`fx.ui.tabs.docx_preview_shell`，这里直接验证构建结果，
不启动 docx2pdf，也不依赖工作区。
"""

from __future__ import annotations

import sys

from PySide6.QtCore import Qt
from PySide6.QtWidgets import QFrame, QStackedWidget, QTextBrowser, QWidget

from fx.ui.tabs.docx_preview_shell import (
    apply_preview_caption,
    build_docx_preview_shell,
    ensure_html_fallback_view,
    set_html_fallback_html,
)


def _build(qtbot):  # noqa: ANN001, ANN202
    tab = QWidget()
    qtbot.addWidget(tab)
    opened: list[bool] = []
    shell = build_docx_preview_shell(tab, open_in_default_app=lambda: opened.append(True))
    return tab, shell, opened


def test_shell_builds_toolbar_status_and_framed_stack(qtbot) -> None:  # noqa: ANN001
    tab, shell, _ = _build(qtbot)

    assert tab.layout() is not None
    toolbar = shell.open_btn.parentWidget()
    assert toolbar.objectName() == "templatePreviewToolbar"
    assert toolbar.minimumHeight() == 36
    assert toolbar.maximumHeight() == 36
    assert shell.stack.count() == 1
    assert shell.stack.currentWidget() is shell.loading_panel
    frame = shell.stack.parentWidget()
    assert isinstance(frame, QFrame)
    assert frame.objectName() == "templatePreviewFrame"
    assert "border: 1px solid #E0E0E0" in frame.styleSheet()


def test_open_button_wires_callback_and_looks_primary(qtbot) -> None:  # noqa: ANN001
    _tab, shell, opened = _build(qtbot)

    assert shell.open_btn.text() == "在 Word/WPS 中打开"
    assert shell.open_btn.property("primary") is True
    assert "导出临时副本后使用系统默认程序打开，并监听保存后同步回工作区" == (
        shell.open_btn.toolTip()
    )
    shell.open_btn.click()
    assert opened == [True]


def test_status_and_caption_start_empty(qtbot) -> None:  # noqa: ANN001
    _tab, shell, _ = _build(qtbot)

    assert shell.status.text() == ""
    assert shell.status.alignment() == Qt.AlignmentFlag.AlignLeft
    assert "font-size: 13px" in shell.status.styleSheet()
    assert shell.caption.text() == ""
    assert shell.caption.wordWrap()
    assert shell.caption.styleSheet() == "color: #9E9E9E; font-size: 12px;"


def test_loading_caption_mentions_pdf_and_html_fallback(qtbot) -> None:  # noqa: ANN001
    _tab, shell, _ = _build(qtbot)

    apply_preview_caption(shell.caption, loading=True, preview_mode="pdf")

    assert shell.caption.text() == (
        "默认使用 docx2pdf 转为 PDF 后预览（需本机 Word，详见日志）。"
        "失败时将尝试 HTML 近似预览。"
    )
    assert shell.caption.styleSheet() == "color: #757575; font-size: 12px;"


def test_finished_caption_depends_on_preview_mode(qtbot) -> None:  # noqa: ANN001
    _tab, shell, _ = _build(qtbot)

    apply_preview_caption(shell.caption, loading=False, preview_mode="pdf")
    assert shell.caption.text() == (
        "下方为转换得到的 PDF，可使用与 PDF 预览相同的翻页、缩放与适配工具条；"
        "也可在 Word/WPS 中打开源文件编辑。"
    )

    apply_preview_caption(shell.caption, loading=False, preview_mode="html")
    assert shell.caption.text() == "PDF 转换不可用，已切换为 HTML 近似预览；建议在 Word 中打开核对版式。"
    assert shell.caption.styleSheet() == "color: #9E9E9E; font-size: 12px;"


def test_html_fallback_falls_back_to_text_browser(qtbot, monkeypatch) -> None:  # noqa: ANN001
    stack = QStackedWidget()
    qtbot.addWidget(stack)
    monkeypatch.setitem(sys.modules, "PySide6.QtWebEngineWidgets", None)

    browser = ensure_html_fallback_view(stack)

    assert isinstance(browser, QTextBrowser)
    assert browser.parent() is stack
    assert browser.isReadOnly()
    assert not browser.openExternalLinks()
    assert browser.textInteractionFlags() == Qt.TextInteractionFlag.TextSelectableByMouse


def test_set_html_fallback_html_writes_content(qtbot) -> None:  # noqa: ANN001
    stack = QStackedWidget()
    qtbot.addWidget(stack)
    browser = QTextBrowser(stack)

    set_html_fallback_html(browser, "<p>正文</p>")

    assert browser.toPlainText() == "正文"
