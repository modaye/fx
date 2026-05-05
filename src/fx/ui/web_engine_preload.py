"""
Qt WebEngine（Chromium）首次创建时会拉起子进程并初始化 GPU/渲染管线。

本模块可在主窗口 ``show()`` 之后，用隐藏容器挂载 ``QWebEngineView`` 并
``setHtml`` 触发 Chromium 初始化，供希望「首次打开 DOCX 预览更快」的用户选用。

**默认不在** :func:`~fx.ui.main_window.launch` 中调用，以免在主窗口层级
挂接 WebEngine 子表面时诱发整窗合成闪烁。需要时在环境中设置
``FX_PREWARM_WEBENGINE=1`` 后启动应用。

说明：

- 勿对 ``setHtml`` 使用虚构 ``https://`` 基址；须使用
  ``WEB_ENGINE_SETHTML_BASE_URL``（``about:blank``），否则会出现 TLS 握手错误日志。
- 可用 ``FX_WEBENGINE_PREWARM_DELAY_MS`` 调整延迟毫秒数。
"""

from __future__ import annotations

import logging
import os

from PySide6.QtCore import QTimer
from PySide6.QtWidgets import QWidget

from fx.ui.preview_base_url import WEB_ENGINE_SETHTML_BASE_URL

_LOG = logging.getLogger(__name__)

_PREWARM_HTML = (
    "<!DOCTYPE html><html><head><meta charset='utf-8'>"
    "<style>html,body{margin:0;padding:0;width:100%;height:100%;}</style>"
    "</head><body></body></html>"
)

# MainWindow 上用于持有预热容器（内含 QWebEngineView）、防止被 GC 回收的属性名。
_HOLDER_ATTR = "_fx_web_engine_prewarm_holder"


def _prewarm_delay_ms() -> int:
    raw = os.environ.get("FX_WEBENGINE_PREWARM_DELAY_MS", "2500")
    try:
        return max(0, int(raw.strip()))
    except ValueError:
        return 2500


def schedule_web_engine_prewarm(host: QWidget, delay_ms: int | None = None) -> None:
    """
    在若干毫秒后尝试预热 WebEngine（若本机 QtWebEngine 不可用则静默跳过）。

    调用方应在主窗口 ``show()`` **之后**再调度。默认延迟较长，以减少与
    首屏稳定期的叠加重绘；可用 ``FX_WEBENGINE_PREWARM_DELAY_MS`` 覆盖。

    设置 ``FX_SKIP_WEBENGINE_PREWARM=1`` 时跳过预热。
    """
    if os.environ.get("FX_SKIP_WEBENGINE_PREWARM", "").strip().lower() in ("1", "true", "yes", "on"):
        _LOG.debug("已跳过 WebEngine 预热（FX_SKIP_WEBENGINE_PREWARM）")
        return
    ms = _prewarm_delay_ms() if delay_ms is None else max(0, delay_ms)
    QTimer.singleShot(ms, lambda: prewarm_web_engine_if_needed(host))


def prewarm_web_engine_if_needed(host: QWidget) -> None:
    """
    若尚未预热，则创建隐藏的 :class:`~PySide6.QtWebEngineWidgets.QWebEngineView`
    并 ``setHtml`` 触发 Chromium 初始化。

    视图挂在 1×1 的 ``QWidget`` 容器内，父子均 ``hide()``，且**不**使用
    ``WA_DontShowOnScreen``，以降低对主窗口合成的干扰。
    """
    existing = getattr(host, _HOLDER_ATTR, None)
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

    setattr(host, _HOLDER_ATTR, holder)
    _LOG.debug("WebEngine 预热已完成（隐藏容器已创建）")


__all__ = ["schedule_web_engine_prewarm", "prewarm_web_engine_if_needed"]
