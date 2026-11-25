"""DWG/DXF 内置预览与编辑：把 cad-editor 的画布嵌进 fx 页签。

## 数据流

虚拟文件系统里没有「本地路径」概念，而 ``cadcore`` 只接受本地文件路径，因此：

1. :class:`~fx.ui.workers.cad_document_load_worker.CadDocumentLoadWorker` 在后台把
   节点字节写成临时副本并解析（真实图纸约 660ms，不能占主线程）；
2. 主线程把文档句柄装进 ``CadCanvas``（``set_document`` 会立刻算视图变换，必须在主线程）；
3. 编辑后用 :meth:`save_to_vfs` 把成品写回节点——写回走 ``cadcore`` 自身的 DWG 写能力，
   不经过临时文件的再次解析。

## 编辑与撤销

画布自带命令面板（32 个命令）与撤销栈。文档被修改时置脏标记，关闭页签前提示保存，
避免用户画了半天却把结果丢掉。
"""

from __future__ import annotations

import contextlib
from pathlib import Path
from typing import Any

from PySide6.QtCore import QTimer, Signal
from PySide6.QtWidgets import QMessageBox, QStackedWidget, QVBoxLayout, QWidget
from loguru import logger

from fx.services.cad.service import CadDocumentLoader
from fx.services.virtual_fs import VirtualFsService
from fx.ui.host_shell import HostShell
from fx.ui.signals import AppSignals
from fx.ui.widgets.busy_indicator import BusyLoadingPanel
from fx.ui.workers.cad_document_load_worker import CadDocumentLoadWorker

#: 状态栏提示的默认显示时长（毫秒）。
_STATUS_TIMEOUT_MS = 5000


class DwgPreviewTab(QWidget):
    """
    虚拟文件节点的 DWG/DXF 预览与编辑页签。

    画布与命令面板来自 ``cad_editor``，本类只负责三件事：
    把字节变成画布能用的文档、把编辑结果写回虚拟文件、管理临时文件生命周期。
    """

    #: 文档已写回虚拟文件系统（参数为节点 id），供树刷新图标/大小。
    saved_to_vfs = Signal(str)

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
        self._loader = CadDocumentLoader(vfs)
        self._worker: CadDocumentLoadWorker | None = None
        self._canvas: QWidget | None = None
        self._dirty = False
        self._load_seq = 0
        self._disposed = False
        """已 cleanup；用于拦截 ``QTimer.singleShot`` 延迟触发的加载。"""

        node = self._vfs.get(self._node_id)
        self._display_name = node.name if node is not None else f"{self._node_id}.dwg"

        self._setup_ui()
        # 延后到事件循环启动后再读盘，避免构造 Tab 时同步阻塞主窗口。
        QTimer.singleShot(0, self._begin_load)

    # ------------------------------------------------------------------ UI

    @property
    def display_name(self) -> str:
        """页签标题用的文件名。"""
        return self._display_name

    @property
    def is_dirty(self) -> bool:
        """画布里的图纸是否已被修改且尚未写回。"""
        return self._dirty

    def _setup_ui(self) -> None:
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(0)

        self._stack = QStackedWidget(self)
        self._busy = BusyLoadingPanel(
            self._stack,
            title="正在加载图纸",
            subtitle="大图纸需要几秒钟；界面就绪后将自动显示。",
            show_bar=True,
        )
        self._stack.addWidget(self._busy)
        self._placeholder = QWidget(self._stack)
        self._stack.addWidget(self._placeholder)
        layout.addWidget(self._stack)
        self._stack.setCurrentWidget(self._busy)

    def _emit_status(self, message: str, timeout_ms: int = _STATUS_TIMEOUT_MS) -> None:
        """往状态栏发一条短消息。"""
        self._signals.status_message.emit(message, timeout_ms)

    # ------------------------------------------------------------ 加载流程

    def _begin_load(self) -> None:
        """启动后台加载。已释放的页签不再加载，避免延迟触发起线程。"""
        if self._disposed:
            return
        self._load_seq += 1
        seq = self._load_seq
        worker = CadDocumentLoadWorker(
            self._vfs,
            self._node_id,
            self._display_name,
            self._loader,
            self,
        )
        self._worker = worker
        worker.finished_ok.connect(lambda doc, path, s=seq: self._on_loaded(doc, path, s))
        worker.failed.connect(lambda msg, s=seq: self._on_failed(msg, s))
        worker.finished.connect(self._on_worker_finished)
        worker.start()

    def _on_loaded(self, document: Any, local_path: str, seq: int) -> None:
        """后台解析完成：在主线程把文档装进画布。"""
        if seq != self._load_seq or document is None:
            return
        del local_path  # 临时文件由 loader 统一管理，这里只需要文档句柄

        canvas = self._create_canvas()
        if canvas is None:
            self._show_error("缺少 cad_editor 画布组件，无法显示图纸。")
            return

        try:
            canvas.set_document(document)  # type: ignore[attr-defined]
        except Exception as exc:  # noqa: BLE001
            logger.exception("CAD 文档装入画布失败: node_id={}", self._node_id)
            self._show_error(f"无法显示图纸：{type(exc).__name__}")
            return

        self._canvas = canvas
        self._stack.insertWidget(1, canvas)
        self._stack.setCurrentWidget(canvas)
        canvas.document_modified.connect(self._on_document_modified)  # type: ignore[attr-defined]
        self._emit_status(f"已打开图纸 {self._display_name}")

    def _create_canvas(self) -> QWidget | None:
        """构造 CAD 画布（带浮动命令面板，支持编辑）。"""
        try:
            from cad_editor import CadCanvas  # noqa: PLC0415 - 延迟导入，缺依赖不影响启动
        except Exception as exc:  # noqa: BLE001
            logger.warning("cad_editor 不可用: {}: {}", type(exc).__name__, exc)
            return None
        return CadCanvas(self._stack, with_palette=True)

    def _on_failed(self, message: str, seq: int) -> None:
        if seq != self._load_seq:
            return
        self._show_error(message)

    def _on_worker_finished(self) -> None:
        worker, self._worker = self._worker, None
        if worker is not None:
            worker.deleteLater()

    def _show_error(self, message: str) -> None:
        """加载失败：切到占位页并提示，避免页签空白无反馈。"""
        self._stack.setCurrentWidget(self._placeholder)
        self._emit_status(message, 8000)
        QMessageBox.warning(self, "打开图纸失败", message)

    def _on_document_modified(self) -> None:
        """画布报告文档已修改：置脏标记。"""
        self._dirty = True

    # ------------------------------------------------------------ 写回虚拟文件

    def save_to_vfs(self) -> bool:
        """
        把当前图纸写回虚拟文件系统节点。

        返回是否写回成功；未加载完成或文档为空时返回 ``False``。
        """
        canvas = self._canvas
        document = getattr(canvas, "document", None) if canvas is not None else None
        if document is None:
            return False

        path: Path | None = None
        try:
            path = self._loader.materialize(self._node_id, self._display_name)
            document.save(str(path))
            data = path.read_bytes()
            self._vfs.write_file_bytes(self._node_id, data)
        except Exception as exc:  # noqa: BLE001
            logger.exception("CAD 图纸写回失败: node_id={}", self._node_id)
            QMessageBox.critical(
                self,
                "保存失败",
                f"无法把图纸写回工作区：{type(exc).__name__}: {exc}",
            )
            return False

        self._dirty = False
        self._emit_status(f"已保存 {self._display_name}")
        self.saved_to_vfs.emit(self._node_id)
        with contextlib.suppress(Exception):
            self._host.notify_file_decoration_refresh(self._node_id)
        return True

    # ---------------------------------------------------------------- 生命周期

    def request_close(self) -> bool:
        """
        页签即将关闭：有未保存修改时询问，返回是否可以关闭。

        宿主在真正移除页签前调用；返回 ``False`` 表示用户选择留下。
        """
        if not self._dirty:
            return True
        choice = QMessageBox.question(
            self,
            "未保存的修改",
            f"图纸「{self._display_name}」有未保存的修改，是否保存后关闭？",
            QMessageBox.StandardButton.Save
            | QMessageBox.StandardButton.Discard
            | QMessageBox.StandardButton.Cancel,
            QMessageBox.StandardButton.Save,
        )
        if choice == QMessageBox.StandardButton.Cancel:
            return False
        if choice == QMessageBox.StandardButton.Save:
            return self.save_to_vfs()
        return True

    def cleanup(self) -> None:
        """释放资源：停后台线程、卸载文档、删临时文件。可重复调用。"""
        self._disposed = True
        worker = self._worker
        self._worker = None
        if worker is not None:
            if worker.isRunning():
                worker.requestInterruption()
                # 真实图纸读盘约 0.7s；给足时间让线程自然结束，避免悬挂线程随进程存活。
                if not worker.wait(5000):
                    logger.warning("CAD 加载线程未在 5 秒内结束: node_id={}", self._node_id)
            worker.deleteLater()

        canvas = self._canvas
        self._canvas = None
        if canvas is not None:
            with contextlib.suppress(Exception):
                canvas.close_document()  # type: ignore[attr-defined]
            # 画布内部持有渲染缓存与命令状态机；显式断开父子关系并排入删除队列，
            # 否则页签关掉后对象仍挂在本页签上，测试里会越积越多。
            with contextlib.suppress(Exception):
                canvas.setParent(None)
            canvas.deleteLater()

        self._loader.release_all()


__all__ = ["DwgPreviewTab"]
