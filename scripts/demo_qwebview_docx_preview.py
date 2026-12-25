"""QWebView + docx-preview 独立 Word 预览演示。

复用应用内的资源服务与 ``QWebView`` 宿主。``QtWebView.initialize()`` 必须在
创建 ``QApplication`` 之前调用。

用法::

    uv run python scripts/demo_qwebview_docx_preview.py
    uv run python scripts/demo_qwebview_docx_preview.py examples/技术文件模版_某省公司.docx
    uv run python scripts/demo_qwebview_docx_preview.py --verify --screenshot tmp_qwebview_docx.png
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path
from typing import Any

from fx.features.document_ops.infrastructure.docx_preview_http import DocxPreviewAssetServer
from fx.ui.qt_webview import initialize_qt_webview

_REPO_ROOT = Path(__file__).resolve().parents[1]
_DEFAULT_DOCX = _REPO_ROOT / "examples" / "安全目标.docx"
_PREVIEW_STATE_SCRIPT = "JSON.stringify(window.__previewState || null)"


def default_docx_path() -> Path:
    """返回演示默认打开的示例 Word 路径。"""
    return _DEFAULT_DOCX


def resolve_docx_path(raw: str | None) -> Path:
    """把命令行路径解析成存在的 ``.docx`` 文件。"""
    path = Path(raw).expanduser() if raw else default_docx_path()
    path = path if path.is_absolute() else (_REPO_ROOT / path)
    path = path.resolve()
    if not path.is_file():
        raise FileNotFoundError(f"找不到 Word 文件: {path}")
    if path.suffix.lower() != ".docx":
        raise ValueError(f"只支持 .docx 文件: {path}")
    return path


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    """解析演示脚本命令行参数。"""
    parser = argparse.ArgumentParser(description="用 QWebView + docx-preview 预览 Word")
    parser.add_argument(
        "docx",
        nargs="?",
        default=None,
        help="要预览的 .docx 路径，默认 examples/安全目标.docx",
    )
    parser.add_argument("--verify", action="store_true", help="渲染结束后自动退出，供验证使用")
    parser.add_argument("--screenshot", type=Path, default=None, help="保存窗口截图的路径")
    parser.add_argument("--timeout-ms", type=int, default=20000, help="等待渲染完成的超时毫秒数")
    return parser.parse_args(argv)


def main(argv: list[str] | None = None) -> int:
    """启动独立预览窗口。"""
    args = parse_args(argv)
    try:
        docx_path = resolve_docx_path(args.docx)
        initialize_qt_webview()
    except (FileNotFoundError, ValueError, RuntimeError, ImportError) as exc:
        print(str(exc), file=sys.stderr)
        return 2

    from PySide6.QtCore import QTimer
    from PySide6.QtWidgets import QApplication, QLabel, QMainWindow, QVBoxLayout, QWidget

    from fx.ui.widgets.embedded_web_view import EmbeddedWebView

    class DemoWindow(QMainWindow):
        """演示窗口：状态行 + 内置网页预览。"""

        def __init__(self) -> None:
            super().__init__()
            self.preview_result: dict[str, Any] | None = None
            self._finished = False
            self.setWindowTitle(f"QWebView Word 预览 · {docx_path.name}")
            self.resize(1100, 800)

            central = QWidget(self)
            layout = QVBoxLayout(central)
            layout.setContentsMargins(0, 0, 0, 0)
            layout.setSpacing(0)
            self._status = QLabel(f"正在打开 {docx_path}", central)
            self._status.setStyleSheet("padding: 8px 12px; color: #444; background: #f5f5f5;")
            layout.addWidget(self._status)
            self._pane = EmbeddedWebView(central)
            layout.addWidget(self._pane, 1)
            self.setCentralWidget(central)

            self._server = DocxPreviewAssetServer(docx_path)
            self._server.start()
            self._pane.load_url(f"{self._server.origin}/viewer.html")

            self._poll = QTimer(self)
            self._poll.setInterval(250)
            self._poll.timeout.connect(self._poll_state)
            self._poll.start()
            self._timeout = QTimer(self)
            self._timeout.setSingleShot(True)
            self._timeout.timeout.connect(self._on_timeout)
            self._timeout.start(max(1000, args.timeout_ms))

        def closeEvent(self, event) -> None:  # noqa: ANN001, N802
            self._poll.stop()
            self._timeout.stop()
            self._server.stop()
            super().closeEvent(event)

        def _poll_state(self) -> None:
            if self._finished:
                return
            self._pane.run_java_script(_PREVIEW_STATE_SCRIPT, self._on_state)

        def _on_state(self, raw: object) -> None:
            if self._finished or raw in (None, "", "null"):
                return
            try:
                state = json.loads(str(raw))
            except json.JSONDecodeError:
                return
            if not isinstance(state, dict) or not state.get("ready"):
                return
            if state.get("ok"):
                page_count = int(state.get("pageCount") or 0)
                text_length = int(state.get("textLength") or 0)
                snippet = str(state.get("text") or "").replace("\n", " ").strip()
                message = f"预览成功：{docx_path.name}，约 {page_count} 页，{text_length} 个字符"
                if snippet:
                    message = f"{message}。开头：{snippet[:80]}"
                self.preview_result = state
                self._finish(True, message)
                return
            self.preview_result = state
            self._finish(False, f"预览失败: {state.get('error') or '未知渲染错误'}")

        def _on_timeout(self) -> None:
            if not self._finished:
                self._finish(False, f"预览超时（{args.timeout_ms} ms）")

        def _finish(self, ok: bool, message: str) -> None:
            if self._finished:
                return
            self._finished = True
            self._poll.stop()
            self._timeout.stop()
            self._status.setText(message)
            print(message, flush=True)
            if args.screenshot is not None:
                QTimer.singleShot(400, lambda: self._save_screenshot_and_maybe_quit(ok))
                return
            if args.verify:
                QApplication.instance().exit(0 if ok else 1)

        def _save_screenshot_and_maybe_quit(self, ok: bool) -> None:
            assert args.screenshot is not None
            args.screenshot.parent.mkdir(parents=True, exist_ok=True)
            self.raise_()
            self.activateWindow()
            QApplication.processEvents()
            screen = self.screen()
            geo = self.frameGeometry()
            pixmap = (
                screen.grabWindow(0, geo.x(), geo.y(), geo.width(), geo.height())
                if screen is not None
                else self.grab()
            )
            saved = pixmap.save(str(args.screenshot))
            print(f"窗口截图{'已保存' if saved else '保存失败'}: {args.screenshot}", flush=True)
            if args.verify:
                QApplication.instance().exit(0 if ok and saved else 1)

    app = QApplication(sys.argv)
    window = DemoWindow()
    window.show()
    return int(app.exec())


if __name__ == "__main__":
    sys.exit(main())
