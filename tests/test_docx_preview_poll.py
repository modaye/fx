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
    tab._view_host = None
    tab._web_pane = None
    tab._poll_timer = SimpleNamespace(stop=lambda: None)
    tab._timeout_timer = SimpleNamespace(stop=lambda: None)
    tab._signals = SimpleNamespace(status_message=SimpleNamespace(emit=lambda *a, **k: None))
    tab._node_id = "n"
    tab._poll_misses = 0
    # 桩宿主没有状态栏，任务上报会直接跳过。
    tab._host = SimpleNamespace()
    tab._task_running = False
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


class _RecordingStatusBar:
    """记下状态栏任务的开始、更新与结束。"""

    def __init__(self) -> None:
        self.events: list[tuple[str, str]] = []

    def start_task(self, task_id: str, title: str, **_kwargs) -> None:
        self.events.append(("start", title))

    def update_task(self, task_id: str, *, status_text: str | None = None, **_kwargs) -> None:
        self.events.append(("update", status_text or ""))

    def finish_task(self, task_id: str, status_text: str = "", **_kwargs) -> None:
        self.events.append(("finish", status_text))

    def fail_task(self, task_id: str, status_text: str) -> None:
        self.events.append(("fail", status_text))


def test_render_progress_goes_to_status_bar_task() -> None:
    """预览区没有进度条，加载状态改在状态栏任务上：开始、页数、完成。"""
    tab = _tab_stub()
    bar = _RecordingStatusBar()
    tab._host = SimpleNamespace(task_status_bar=lambda: bar)

    tab._start_status_task("方案.docx")
    tab._on_preview_state('{"ready": false, "pageCount": 12}')
    tab._on_preview_state('{"ready": true, "ok": true, "pageCount": 54}')

    assert bar.events == [
        ("start", "Word 预览：方案.docx"),
        ("update", "已渲染 12 页…"),
        ("finish", "预览完成，约 54 页"),
    ]
    assert tab._task_running is False


def test_closing_tab_mid_render_ends_status_task() -> None:
    """渲染中途关掉页签，状态栏任务要结束，不能一直挂着。"""
    tab = _tab_stub()
    bar = _RecordingStatusBar()
    tab._host = SimpleNamespace(task_status_bar=lambda: bar)
    tab._start_status_task("方案.docx")

    tab._finish_status_task("预览已关闭", failed=True)
    tab._finish_status_task("预览已关闭", failed=True)

    assert bar.events[-1] == ("fail", "预览已关闭")
    assert [kind for kind, _ in bar.events].count("fail") == 1
