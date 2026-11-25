"""
Qt WebEngine（Chromium）首次创建时会拉起子进程并初始化 GPU/渲染管线。

默认在 :func:`~fx.ui.main_window.launch` 里、**构造 MainWindow 之前**调用
:func:`prewarm_web_engine_standalone_before_main_window`：使用与主窗无关的
顶层 ``QWidget``（``WA_DontShowOnScreen``）挂载 ``QWebEngineView`` 并 ``setHtml``，
尽量在**主窗合成树之外**完成 Chromium 冷启动，减轻主窗 ``show()`` 后再挂
WebEngine 子表面时的闪烁。

若仍需在主窗就绪后补一次（旧调用方），可使用 :func:`schedule_web_engine_prewarm`；
:func:`prewarm_web_engine_if_needed` 在检测到应用级已完成独立预热时会直接返回。

不需要预热时设置 ``FX_SKIP_WEBENGINE_PREWARM=1``。

说明：

- 勿对 ``setHtml`` 使用虚构 ``https://`` 基址；须使用
  ``WEB_ENGINE_SETHTML_BASE_URL``（``about:blank``），否则会出现 TLS 握手错误日志。
- ``FX_WEBENGINE_PREWARM_DELAY_MS`` 仅作用于 :func:`schedule_web_engine_prewarm` 的延迟调度；
  独立预热在 MainWindow 之前同步执行（可选 ``processEvents`` 让首帧前多推进几步）。
"""

from __future__ import annotations

import logging
import os

from PySide6.QtCore import QCoreApplication, Qt, QTimer
from PySide6.QtWidgets import QApplication, QWidget

from fx.ui.preview_base_url import WEB_ENGINE_SETHTML_BASE_URL

_LOG = logging.getLogger(__name__)

_PREWARM_HTML = (
    "<!DOCTYPE html><html><head><meta charset='utf-8'>"
    "<style>html,body{margin:0;padding:0;width:100%;height:100%;}</style>"
    "</head><body></body></html>"
)

# QApplication 上保存独立预热根部件，防止 GC 且供 prewarm_web_engine_if_needed 检测。
_APP_PREWARM_PROPERTY = "_fx_webengine_standalone_prewarm_root"

# MainWindow 上用于持有「主窗内」预热容器（旧路径），防止被 GC 回收。
_HOST_HOLDER_ATTR = "_fx_web_engine_prewarm_holder"


def _should_skip_prewarm() -> bool:
    return os.environ.get("FX_SKIP_WEBENGINE_PREWARM", "").strip().lower() in ("1", "true", "yes", "on")


def _app_prewarm_holder(app: QApplication | None) -> QWidget | None:
    if app is None:
        return None
    w = app.property(_APP_PREWARM_PROPERTY)
    return w if isinstance(w, QWidget) else None


def prewarm_web_engine_standalone_before_main_window(app: QApplication) -> None:
    """
    在创建 MainWindow 之前预热 WebEngine：独立顶层隐藏容器，不挂入主窗合成树。

    成功时在 ``app`` 上设置动态属性 ``_fx_webengine_standalone_prewarm_root`` 持有根部件，
    应用退出前一直保留，避免 Chromium 进程被过早回收。
    """
    if _should_skip_prewarm():
        _LOG.debug("已跳过 WebEngine 预热（FX_SKIP_WEBENGINE_PREWARM）")
        return
    if _app_prewarm_holder(app) is not None:
        return
    try:
        from PySide6.QtWebEngineWidgets import QWebEngineView
    except (ImportError, OSError) as e:
        _LOG.debug("跳过 WebEngine 预热（不可用）: %s", e)
        return

    root = QWidget(
        None,
        Qt.WindowType.Tool | Qt.WindowType.FramelessWindowHint,
    )
    root.setAttribute(Qt.WidgetAttribute.WA_DontShowOnScreen, True)
    root.setFixedSize(1, 1)
    root.move(-10000, -10000)
    root.hide()

    view = QWebEngineView(root)
    view.setFixedSize(1, 1)
    view.hide()
    view.setHtml(_PREWARM_HTML, WEB_ENGINE_SETHTML_BASE_URL)

    app.setProperty(_APP_PREWARM_PROPERTY, root)
    # 让 Chromium 在构造主窗之前多推进几步（仍可能未完全 loadFinished，但子进程通常已拉起）。
    for _ in range(16):
        QCoreApplication.processEvents()
    _LOG.debug("WebEngine 独立预热已完成（MainWindow 之前）")


def _prewarm_delay_ms() -> int:
    raw = os.environ.get("FX_WEBENGINE_PREWARM_DELAY_MS", "400")
    try:
        return max(0, int(raw.strip()))
    except ValueError:
        return 400


def schedule_web_engine_prewarm(host: QWidget, delay_ms: int | None = None) -> None:
    """
    在若干毫秒后尝试在 ``host`` 上挂载隐藏 WebEngine（若尚未做过独立预热）。

    若 :func:`prewarm_web_engine_standalone_before_main_window` 已成功，则本函数直接返回。
    """
    if _should_skip_prewarm():
        _LOG.debug("已跳过 WebEngine 预热（FX_SKIP_WEBENGINE_PREWARM）")
        return
    app = QApplication.instance()
    if app is not None and _app_prewarm_holder(app) is not None:
        return
    ms = _prewarm_delay_ms() if delay_ms is None else max(0, delay_ms)
    QTimer.singleShot(ms, lambda: prewarm_web_engine_if_needed(host))


def prewarm_web_engine_if_needed(host: QWidget) -> None:
    """
    若尚未预热，则在 ``host``（通常为 MainWindow）内创建隐藏 ``QWebEngineView``。

    若应用级已完成 :func:`prewarm_web_engine_standalone_before_main_window`，则不再向主窗挂载。
    """
    app = QApplication.instance()
    if app is not None and _app_prewarm_holder(app) is not None:
        return
    existing = getattr(host, _HOST_HOLDER_ATTR, None)
    if existing is not None:
        return
    try:
        from PySide6.QtWebEngineWidgets import QWebEngineView
    except (ImportError, OSError) as e:
        _LOG.debug("跳过 WebEngine 预热（不可用）: %s", e)
        return

    anchor: QWidget = host
    central = host.centralWidget() if hasattr(host, "centralWidget") else None
    if central is not None:
        anchor = central

    holder = QWidget(anchor)
    holder.setFixedSize(1, 1)
    ax = max(0, anchor.width() - 1)
    ay = max(0, anchor.height() - 1)
    holder.move(ax, ay)
    holder.hide()

    view = QWebEngineView(holder)
    view.setFixedSize(1, 1)
    view.hide()
    view.setHtml(_PREWARM_HTML, WEB_ENGINE_SETHTML_BASE_URL)

    setattr(host, _HOST_HOLDER_ATTR, holder)
    _LOG.debug("WebEngine 预热已完成（主窗内隐藏容器）")


__all__ = [
    "prewarm_web_engine_standalone_before_main_window",
    "schedule_web_engine_prewarm",
    "prewarm_web_engine_if_needed",
]
