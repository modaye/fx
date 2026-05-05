"""
QWebEngineView.setHtml 的 ``baseUrl`` 说明。

若使用 ``https://`` 指向并不提供 TLS 的虚构主机（例如 ``fx.local``），
Chromium 仍会尝试建立 TLS 连接，从而在控制台输出 SSL handshake 失败类日志，
并可能带来不必要的网络与合成开销。

当前 DOCX 预览 HTML 为自包含片段（无相对 ``src`` 等），使用 ``about:blank``
作为基址即可满足解析需求且不触发对外连接。
"""

from __future__ import annotations

from PySide6.QtCore import QUrl

WEB_ENGINE_SETHTML_BASE_URL = QUrl("about:blank")

__all__ = ["WEB_ENGINE_SETHTML_BASE_URL"]
