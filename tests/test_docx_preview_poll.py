"""Word 预览的状态轮询：回调拿不到值时不能把这次轮询丢掉。

对应用户反馈：54 页的文档卡在「正在准备预览」不动。

实测在 QWebView 里连续调 runJavaScript，回调经常收到 None——
页面繁忙时（正在渲染大文档）Qt 拿不到返回值。原逻辑遇到 None 直接
return，等于这次轮询被丢弃；如果连续多次都拿不到，就永远等不到 ready，
最后只能等 20 秒超时，用户看到的就是一直转圈。
"""

from __future__ import annotations

from types import SimpleNamespace

import pytest

from fx.ui.tabs.docx_preview_tab import DocxPreviewTab


def _tab_stub() -> DocxPreviewTab:
    """只装配状态轮询需要的那部分。"""
    tab = DocxPreviewTab.__new__(DocxPreviewTab)
    tab._prepare_destroy_done = False
    tab._render_ready = False
    tab._stack = None
    tab._web_pane = None
    tab._poll_timer = SimpleNamespace(stop=lambda: None)
    tab._timeout_timer = SimpleNamespace(stop=lambda: None)
    tab._caption = None
    tab._status = None
    tab._preview_mode = "qwebview"
    tab._signals = SimpleNamespace(status_message=SimpleNamespace(emit=lambda *a, **k: None))
    tab._node_id = "n"
    tab._vfs = SimpleNamespace(get=lambda _n: SimpleNamespace(name="a.docx"))
    tab._poll_misses = 0
    return tab


def test_none_result_does_not_drop_the_poll() -> None:
    """回调收到 None 时只记一次未命中，不能当成永久失败。"""
    tab = _tab_stub()
    tab._on_preview_state(None)
    assert tab._render_ready is False
    assert tab._poll_misses == 1
    tab._on_preview_state("null")
    assert tab._poll_misses == 2


def test_ready_state_still_completes() -> None:
    """正常拿到 ready 时仍然完成，未命中计数清零。"""
    tab = _tab_stub()
    tab._poll_misses = 3
    tab._on_preview_state('{"ready": true, "ok": true, "pageCount": 54}')
    assert tab._render_ready is True
    assert tab._poll_misses == 0


def test_error_state_still_reported() -> None:
    """渲染报错仍要提示，不能被未命中逻辑吞掉。"""
    tab = _tab_stub()
    failed: list[str] = []
    tab._fail_preview = lambda message: failed.append(message)  # type: ignore[method-assign]
    tab._on_preview_state('{"ready": true, "ok": false, "error": "JSZip 未能加载"}')
    assert failed and "JSZip" in failed[0]


def test_not_ready_state_keeps_polling() -> None:
    """ready=false 表示还在渲染，继续轮询。"""
    tab = _tab_stub()
    tab._on_preview_state('{"ready": false}')
    assert tab._render_ready is False
    assert tab._poll_misses == 0
