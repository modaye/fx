"""Qt WebView 初始化。

``QtWebView.initialize()`` 必须在创建 ``QApplication`` 之前调用，否则
``QWebView`` 后端无法就绪。本模块可重复调用，第二次起直接返回。
"""

from __future__ import annotations

from PySide6.QtWidgets import QApplication

_INITIALIZED = False


def initialize_qt_webview() -> None:
    """在创建应用实例之前初始化 Qt WebView。"""
    global _INITIALIZED
    if _INITIALIZED:
        return
    if QApplication.instance() is not None:
        raise RuntimeError("QtWebView.initialize() 必须在创建 QApplication 之前调用")
    from PySide6.QtWebView import QtWebView

    QtWebView.initialize()
    _INITIALIZED = True


__all__ = ["initialize_qt_webview"]
