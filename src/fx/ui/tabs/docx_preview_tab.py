"""Word 预览 Tab：用 ``QWebView`` 加载本地 ``docx-preview`` 渲染 ``.docx``。"""

from __future__ import annotations

import json
import logging
from pathlib import Path

from PySide6.QtCore import QCoreApplication, QEvent, QTimer
from PySide6.QtWidgets import QLabel, QMessageBox, QStackedWidget, QWidget

from fx.services.docx_preview_http import DocxPreviewAssetServer
from fx.services.virtual_fs import VirtualFsService
from fx.services.external_edit import ExternalEditCommit
from fx.ui.external_edit_client import ExternalEditClient
from fx.ui.host_shell import HostShell
from fx.ui.signals import AppSignals
from fx.ui.system_open import write_temp_copy
from fx.ui.tabs.docx_preview_shell import (
    DocxPreviewShell,
    apply_preview_caption,
    build_docx_preview_shell,
)
from fx.ui.widgets.busy_indicator import BusyLoadingPanel
from fx.ui.widgets.embedded_web_view import EmbeddedWebView

_LOG = logging.getLogger(__name__)
_PREVIEW_STATE_SCRIPT = "JSON.stringify(window.__previewState || null)"
_PREVIEW_MODE = "qwebview"
_POLL_INTERVAL_MS = 250
#: 大文档（实测 54 页、8MB）在低配机上可能超过 20 秒。放宽到 90 秒。
_RENDER_TIMEOUT_MS = 90000
#: 连续这么多次拿不到状态，就改用页面文字判断是否已渲染完成。
_POLL_MISS_LIMIT = 8
#: 兜底探测：已渲染出若干 section 或页面文字够长，就认为渲染完成。
_PAGE_PROBE_SCRIPT = """
(() => {
  const sections = document.querySelectorAll('section.docx').length;
  const status = (document.getElementById('status') || {}).textContent || '';
  const textLen = ((document.getElementById('container') || {}).innerText || '').trim().length;
  return JSON.stringify({ sections: sections, status: status, textLen: textLen });
})()
"""


class DocxPreviewTab(QWidget):
    """
    预览 ``.docx``：把文档交给本机回环 HTTP 服务，由 ``QWebView`` 中的
    ``docx-preview`` 渲染。版式是 HTML 近似效果，正式排版仍应在 Word/WPS 中核对。
    """

    def __init__(
        self,
        node_id: str,
        vfs: VirtualFsService,
        host: HostShell,
    ) -> None:
        super().__init__(None)
        self._node_id = node_id
        self._vfs = vfs
        self._host = host
        self._signals: AppSignals = host.signals
        self._local_docx: Path | None = None
        self._preview_mode: str = _PREVIEW_MODE
        self._variables: list[str] = []

        self._stack: QStackedWidget | None = None
        self._loading_panel: BusyLoadingPanel | None = None
        self._caption: QLabel | None = None
        self._status: QLabel | None = None
        self._web_pane: EmbeddedWebView | None = None
        self._server: DocxPreviewAssetServer | None = None

        self._external_reload_seq = 0
        self._external_generation = 0
        self._render_ready = False
        #: 连续多少次轮询没拿到 __previewState。用来触发页面文字兜底。
        self._poll_misses = 0

        self._defer_timer = QTimer(self)
        self._defer_timer.setSingleShot(True)
        self._defer_timer.timeout.connect(self._finalize_preview_shell)
        self._poll_timer = QTimer(self)
        self._poll_timer.setInterval(_POLL_INTERVAL_MS)
        self._poll_timer.timeout.connect(self._poll_preview_state)
        self._timeout_timer = QTimer(self)
        self._timeout_timer.setSingleShot(True)
        self._timeout_timer.timeout.connect(self._on_render_timeout)
        # deleteLater 销毁路径通常不会触发 closeEvent；prepare_destroy 依赖此标志做幂等清理。
        self._prepare_destroy_done: bool = False
        self._setup_ui()
        self._status.setText("正在打开预览…")
        self._set_loading_caption(True)
        self._defer_timer.start(0)
        self._external_edit_client = ExternalEditClient(
            host.external_edits,
            self._node_id,
            self.apply_external_commit,
            self,
            signals=self._signals,
            reload_from_vfs=self.reload_from_vfs,
        )

    def _setup_ui(self) -> None:
        shell: DocxPreviewShell = build_docx_preview_shell(
            self,
            open_in_default_app=self._open_in_default_app,
        )
        self._open_btn = shell.open_btn
        self._status = shell.status
        self._caption = shell.caption
        self._stack = shell.stack
        self._loading_panel = shell.loading_panel

    def _set_loading_caption(self, loading: bool) -> None:
        if self._caption is None:
            return
        apply_preview_caption(self._caption, loading=loading, preview_mode=self._preview_mode)

    def event(self, event: QEvent) -> bool:  # type: ignore[override]
        """在对象因 ``deleteLater`` 真正析构前停止预览服务并丢弃已排队的槽调用。"""
        if event.type() == QEvent.Type.DeferredDelete:
            self.prepare_destroy()
        return super().event(event)

    def prepare_destroy(self) -> None:
        """
        在 Tab 从 ``QTabWidget`` 移除并 ``deleteLater`` 之前释放资源。

        ``QWidget`` 经 ``deleteLater`` 销毁时通常**不会**触发 ``closeEvent``。
        本方法幂等，可从主窗口关闭 Tab 时显式调用，也可由 ``DeferredDelete`` 事件路径触发。
        """
        if self._prepare_destroy_done:
            return
        self._prepare_destroy_done = True

        if self._defer_timer.isActive():
            self._defer_timer.stop()
        self._poll_timer.stop()
        self._timeout_timer.stop()
        self._stop_server()

        QCoreApplication.removePostedEvents(self)
        self._discard_local_docx()

    def _finalize_preview_shell(self) -> None:
        """创建 ``QWebView`` 承载区；具体加载在 ``_load_preview``。"""
        if self._prepare_destroy_done or self._stack is None:
            return
        try:
            pane = EmbeddedWebView(self._stack)
        except Exception as exc:  # noqa: BLE001
            _LOG.warning("无法创建 QWebView: %s", exc)
            QMessageBox.warning(self, "预览失败", f"无法创建内置网页预览:\n{exc}")
            self._set_loading_caption(False)
            return
        pane.set_load_finished_handler(self._on_page_load_finished)
        self._web_pane = pane
        self._stack.addWidget(pane)
        QTimer.singleShot(0, self._load_preview)

    def _materialize_docx(self) -> Path:
        if self._local_docx is not None:
            return self._local_docx
        node = self._vfs.get(self._node_id)
        name = node.name if node else "preview.docx"
        data = self._vfs.read_file_bytes(self._node_id)
        self._local_docx = write_temp_copy(name, data, prefix="fx_docx_")
        return self._local_docx

    def _emit_status(self, msg: str, timeout_ms: int = 4000) -> None:
        self._signals.status_message.emit(msg, timeout_ms)

    def _load_preview(self) -> None:
        if self._prepare_destroy_done:
            return
        node = self._vfs.get(self._node_id)
        display_name = node.name if node else "文档"
        self._set_loading_caption(True)
        self._status.setText(f"正在加载「{display_name}」…")
        if self._stack is not None and self._loading_panel is not None:
            self._stack.setCurrentWidget(self._loading_panel)

        try:
            docx_path = self._materialize_docx()
            self._ensure_server(docx_path)
        except Exception as exc:  # noqa: BLE001
            self._fail_preview(f"无法准备预览:\n{exc}")
            return

        assert self._server is not None
        assert self._web_pane is not None
        self._render_ready = False
        self._web_pane.load_url(f"{self._server.origin}/viewer.html")
        self._poll_timer.start()
        self._timeout_timer.start(_RENDER_TIMEOUT_MS)
        self._status.setText(f"当前文件: {display_name}")

    def _ensure_server(self, docx_path: Path) -> None:
        if self._server is None:
            self._server = DocxPreviewAssetServer(docx_path)
            self._server.start()
            return
        self._server.set_docx_path(docx_path)

    def _on_page_load_finished(self, ok: bool, error: str) -> None:
        if self._prepare_destroy_done or self._render_ready:
            return
        if not ok:
            self._fail_preview(f"预览页加载失败:\n{error}")

    def _poll_preview_state(self) -> None:
        if self._prepare_destroy_done or self._render_ready or self._web_pane is None:
            return
        self._web_pane.run_java_script(_PREVIEW_STATE_SCRIPT, self._on_preview_state)

    def _on_preview_state(self, raw: object) -> None:
        """
        处理一次状态轮询结果。

        ``runJavaScript`` 在页面繁忙时经常回调 ``None``（Qt 拿不到返回值）。
        这时不能把这次轮询当成"还没好"就丢掉——大文档渲染期间可能连续多次
        都拿不到值，一直等不到 ready 就只能等超时。这里记下未命中次数，
        并在连续拿不到时改为直接读页面文字来判断是否渲染完成。
        """
        if self._prepare_destroy_done or self._render_ready:
            return
        if raw in (None, "", "null"):
            self._poll_misses += 1
            if self._poll_misses >= _POLL_MISS_LIMIT:
                # 连续拿不到状态：页面可能仍在渲染，靠文字兜底判断。
                self._poll_misses = 0
                self._probe_page_text()
            return
        try:
            state = json.loads(str(raw))
        except json.JSONDecodeError:
            return
        if not isinstance(state, dict):
            return
        if not state.get("ready"):
            return
        self._poll_misses = 0
        if state.get("ok"):
            self._complete_preview(int(state.get("pageCount") or 0))
            return
        error = str(state.get("error") or "未知渲染错误")
        self._fail_preview(f"无法渲染文档:\n{error}")

    def _probe_page_text(self) -> None:
        """状态拿不到时，直接看页面是否已经画出内容。"""
        if self._web_pane is None or self._render_ready:
            return
        self._web_pane.run_java_script(_PAGE_PROBE_SCRIPT, self._on_page_probe)

    def _on_page_probe(self, raw: object) -> None:
        """
        兜底判断：页面已画出若干 section、或状态栏显示完成，就认为预览可用。

        这条路径只在 ``runJavaScript`` 连续拿不到 ``__previewState`` 时才走，
        避免大文档因状态读不到而一直转圈。
        """
        if self._prepare_destroy_done or self._render_ready:
            return
        if raw in (None, "", "null"):
            return
        try:
            info = json.loads(str(raw))
        except json.JSONDecodeError:
            return
        if not isinstance(info, dict):
            return
        sections = int(info.get("sections") or 0)
        text_len = int(info.get("textLen") or 0)
        status = str(info.get("status") or "")
        done = sections > 0 or "预览完成" in status or text_len > 200
        if not done:
            return
        self._complete_preview(sections or 0)

    def _complete_preview(self, page_count: int) -> None:
        """标记预览完成并切到网页视图。"""
        self._render_ready = True
        self._poll_misses = 0
        self._poll_timer.stop()
        self._timeout_timer.stop()
        if self._stack is not None and self._web_pane is not None:
            self._stack.setCurrentWidget(self._web_pane)
        self._set_loading_caption(False)
        display_name = self._display_name()
        if self._status is not None:
            pages = f"，约 {page_count} 页" if page_count else ""
            self._status.setText(f"当前文件: {display_name}{pages}")
        self._emit_status("Word 文档已渲染预览")

    def _on_render_timeout(self) -> None:
        if self._prepare_destroy_done or self._render_ready:
            return
        self._fail_preview("预览超时，页面可能未完成渲染。可在 Word/WPS 中打开源文件。")

    def _fail_preview(self, message: str) -> None:
        self._poll_timer.stop()
        self._timeout_timer.stop()
        self._set_loading_caption(False)
        if self._status is not None:
            self._status.setText("预览失败")
        QMessageBox.warning(self, "预览失败", message)

    def _display_name(self) -> str:
        node = self._vfs.get(self._node_id)
        return node.name if node else "文档"

    def _accepts_external_generation(self, generation: int | None) -> bool:
        """外部保存触发的转换，只有仍是服务里的当前代次才显示。"""
        if generation is None:
            return True
        return bool(self._host.external_edits.is_current(self._node_id, generation))

    def apply_external_commit(self, commit: ExternalEditCommit) -> None:
        """用已提交的外部保存重建 Word 预览。"""
        if self._prepare_destroy_done or commit.generation < self._external_generation:
            return
        if not self._accepts_external_generation(commit.generation):
            return
        self._external_generation = commit.generation
        self._show_docx_bytes(commit.data, external_generation=commit.generation)

    def reload_from_vfs(self, *, source_path: Path | None = None) -> None:
        del source_path
        if self._prepare_destroy_done:
            return
        try:
            data = self._vfs.read_file_bytes(self._node_id)
        except Exception as exc:  # noqa: BLE001
            QMessageBox.warning(self, "刷新失败", f"无法读取工作区文件:\n{exc}")
            return
        self._show_docx_bytes(data, external_generation=None)

    def _show_docx_bytes(self, data: bytes, *, external_generation: int | None) -> None:
        """用给定字节重建预览。``external_generation`` 来自外部编辑服务。"""
        self._discard_local_docx()
        node = self._vfs.get(self._node_id)
        self._local_docx = write_temp_copy(
            node.name if node is not None else "preview.docx",
            data,
            prefix="fx_docx_",
        )
        del external_generation
        self._external_reload_seq += 1
        token = self._external_reload_seq
        self._set_loading_caption(True)
        self._status.setText("正在刷新预览…")
        if self._stack is not None and self._loading_panel is not None:
            self._stack.setCurrentWidget(self._loading_panel)
        QTimer.singleShot(0, lambda generation=token: self._run_external_reload(generation))
        self._emit_status("已从外部编辑更新预览", 3500)

    def _run_external_reload(self, generation: int) -> None:
        """只执行最新一次外部保存触发的预览重建。更早排上的转换直接丢掉。"""
        if generation != self._external_reload_seq or self._prepare_destroy_done:
            return
        self._load_preview()

    def _open_in_default_app(self) -> None:
        node = self._vfs.get(self._node_id)
        name = node.name if node else "preview.docx"
        self._host.open_node_with_system_default(self._node_id, filename=name, prefix="fx_docx_")

    def _stop_server(self) -> None:
        if self._server is None:
            return
        self._server.stop()
        self._server = None

    def _discard_local_docx(self) -> None:
        if self._local_docx is None:
            return
        self._host.unregister_external_temp_path(self._local_docx)
        if self._local_docx.exists():
            try:
                self._local_docx.unlink()
            except OSError:
                pass
        self._local_docx = None

    @property
    def variables(self) -> list[str]:
        return self._variables

    def closeEvent(self, event) -> None:  # type: ignore[override]
        self.prepare_destroy()
        super().closeEvent(event)
