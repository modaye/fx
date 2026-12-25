"""Word 预览用的本机静态资源服务。

``QWebView`` 通过 ``http://127.0.0.1`` 加载 ``viewer.html``、``docx-preview``
脚本和当前 ``.docx``。页面因此拥有正常 origin，前端库才能 ``fetch`` 文档。
服务只绑定回环地址，路由走白名单，不暴露整个磁盘。
"""

from __future__ import annotations

import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import unquote, urlparse

_STATIC_ROUTES: dict[str, tuple[str, str]] = {
    "/": ("viewer.html", "text/html; charset=utf-8"),
    "/viewer.html": ("viewer.html", "text/html; charset=utf-8"),
    "/vendor/jszip.min.js": ("vendor/jszip.min.js", "application/javascript; charset=utf-8"),
    "/vendor/docx-preview.min.js": (
        "vendor/docx-preview.min.js",
        "application/javascript; charset=utf-8",
    ),
}
_DOCX_MIME = "application/vnd.openxmlformats-officedocument.wordprocessingml.document"


def docx_preview_asset_dir() -> Path:
    """返回包内 Word 预览静态资源目录。"""
    return Path(__file__).resolve().parents[3] / "resources" / "docx_preview"


class DocxPreviewAssetServer:
    """只绑定 ``127.0.0.1`` 的 Word 预览资源服务。"""

    def __init__(self, docx_path: Path, *, asset_dir: Path | None = None) -> None:
        self._asset_dir = (asset_dir or docx_preview_asset_dir()).resolve()
        self._docx_path = docx_path.resolve()
        self._httpd: ThreadingHTTPServer | None = None
        self._thread: threading.Thread | None = None

    @property
    def origin(self) -> str:
        """返回 ``http://127.0.0.1:<port>``。"""
        if self._httpd is None:
            raise RuntimeError("预览服务尚未启动")
        host, port = self._httpd.server_address[:2]
        return f"http://{host}:{port}"

    def set_docx_path(self, docx_path: Path) -> None:
        """更换当前对外提供的 Word 文件。"""
        self._docx_path = docx_path.resolve()

    def start(self) -> None:
        """在后台线程启动 HTTP 服务。"""
        if self._httpd is not None:
            return
        if not (self._asset_dir / "viewer.html").is_file():
            raise FileNotFoundError(f"缺少预览页: {self._asset_dir / 'viewer.html'}")
        handler = _make_handler(self)
        httpd = ThreadingHTTPServer(("127.0.0.1", 0), handler)
        httpd.daemon_threads = True
        thread = threading.Thread(
            target=httpd.serve_forever,
            name="fx-docx-preview-http",
            daemon=True,
        )
        thread.start()
        self._httpd = httpd
        self._thread = thread

    def stop(self) -> None:
        """停止 HTTP 服务并释放端口。"""
        httpd = self._httpd
        thread = self._thread
        self._httpd = None
        self._thread = None
        if httpd is None:
            return
        httpd.shutdown()
        httpd.server_close()
        if thread is not None:
            thread.join(timeout=2)

    @property
    def docx_path(self) -> Path:
        """当前对外提供的 Word 文件。"""
        return self._docx_path

    @property
    def asset_dir(self) -> Path:
        """静态资源目录。"""
        return self._asset_dir


def _make_handler(server: DocxPreviewAssetServer) -> type[BaseHTTPRequestHandler]:
    """构造绑定当前预览服务的请求处理器。"""

    class PreviewRequestHandler(BaseHTTPRequestHandler):
        """按白名单返回预览页、脚本和当前 Word 文件。"""

        def do_GET(self) -> None:  # noqa: N802
            parsed = urlparse(self.path)
            route = unquote(parsed.path)
            if route == "/document.docx":
                self._send_file(server.docx_path, _DOCX_MIME)
                return
            mapped = _STATIC_ROUTES.get(route)
            if mapped is None:
                self.send_error(404, "Not Found")
                return
            relative, content_type = mapped
            target = (server.asset_dir / relative).resolve()
            if not _is_within(target, server.asset_dir) or not target.is_file():
                self.send_error(404, "Not Found")
                return
            self._send_file(target, content_type)

        def log_message(self, format: str, *args: object) -> None:  # noqa: A003
            return

        def _send_file(self, path: Path, content_type: str) -> None:
            data = path.read_bytes()
            self.send_response(200)
            self.send_header("Content-Type", content_type)
            self.send_header("Content-Length", str(len(data)))
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            self.wfile.write(data)

    return PreviewRequestHandler


def _is_within(path: Path, root: Path) -> bool:
    """判断 ``path`` 是否位于 ``root`` 目录内。"""
    try:
        path.relative_to(root)
    except ValueError:
        return False
    return True


__all__ = ["DocxPreviewAssetServer", "docx_preview_asset_dir"]
