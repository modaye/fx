"""把 ``QWebView`` 嵌进 Qt Widgets 布局。

``QWebView`` 是 ``QWindow``，必须通过 :meth:`QWidget.createWindowContainer`
包成普通控件，才能放进 Tab、分割条或普通布局。容器接管窗口几何和显隐。
"""

from __future__ import annotations

from collections.abc import Callable

from PySide6.QtCore import QUrl
from PySide6.QtWidgets import QVBoxLayout, QWidget


class EmbeddedWebView(QWidget):
    """Widgets 宿主：内部持有一个 ``QWebView`` 及其窗口容器。"""

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        from PySide6.QtWebView import QWebView, QWebViewLoadingInfo, QWebViewSettings

        self._LoadStatus = QWebViewLoadingInfo.LoadStatus
        self._view = QWebView()
        settings = self._view.settings()
        settings.setAttribute(QWebViewSettings.WebAttribute.JavaScriptEnabled, True)

        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(0)
        self._container = QWidget.createWindowContainer(self._view, self)
        layout.addWidget(self._container)

        self._view.loadingChanged.connect(self._on_loading_changed)
        self._load_finished: Callable[[bool, str], None] | None = None

    @property
    def view(self):  # noqa: ANN201
        """返回底层 ``QWebView``，供需要直接调用信号的宿主使用。"""
        return self._view

    def set_load_finished_handler(self, handler: Callable[[bool, str], None] | None) -> None:
        """页面加载结束时回调 ``(成功, 错误信息)``。"""
        self._load_finished = handler

    def load_url(self, url: str) -> None:
        """加载指定 URL。"""
        self._view.setUrl(QUrl(url))

    def run_java_script(self, script: str, callback: Callable[[object], None]) -> None:
        """在当前页面执行脚本，并把结果交给 ``callback``。"""
        self._view.runJavaScript(script, callback)

    def _on_loading_changed(self, loading_info) -> None:  # noqa: ANN001
        if self._load_finished is None:
            return
        status = loading_info.status()
        if status == self._LoadStatus.Succeeded:
            self._load_finished(True, "")
            return
        if status == self._LoadStatus.Failed:
            self._load_finished(False, loading_info.errorString() or "页面加载失败")


__all__ = ["EmbeddedWebView"]
