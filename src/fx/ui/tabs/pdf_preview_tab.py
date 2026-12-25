"""PDF 内置预览：对齐 py-tplx ``PdfPreviewTab``（QtPdf + 完整工具条）。"""

from __future__ import annotations

from pathlib import Path

from PySide6.QtCore import QTimer
from PySide6.QtPdf import QPdfDocument
from PySide6.QtWidgets import QMessageBox, QStackedWidget, QVBoxLayout, QWidget

from fx.core.vfs.service import VirtualFsService
from fx.core.external_edit.types import ExternalEditCommit
from fx.ui.external_edit_client import ExternalEditClient
from fx.presentation.ports.host import HostShell
from fx.ui.signals import AppSignals
from fx.ui.widgets.busy_indicator import BusyLoadingPanel
from fx.ui.widgets.pdf_viewer_panel import PdfViewerPanel
from fx.presentation.adapters.qt_task_runtime import attach_task_worker
from fx.presentation.adapters.qt_worker_lifecycle import release_qthread
from fx.ui.workers.pdf_preview_prepare_worker import PdfPreviewPrepareWorker


class PdfPreviewTab(QWidget):
    """
    虚拟文件节点 PDF 预览：落地临时文件后以 QtPdf 渲染。

    工具条与交互与 ``py_tplx.ui.tabs.file_preview_tabs.PdfPreviewTab`` 对齐。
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
        self._local_path: Path | None = None
        self._signals: AppSignals = host.signals

        node = self._vfs.get(self._node_id)
        self._display_name = node.name if node else f"{self._node_id}.pdf"

        self._pdf_prepare_worker: PdfPreviewPrepareWorker | None = None
        self._pdf_load_seq: int = 0
        self._external_generation = 0
        self._disposed = False

        self._setup_ui()
        self._external_edit_client = ExternalEditClient(
            host.external_edits,
            self._node_id,
            self.apply_external_commit,
            self,
            signals=self._signals,
            reload_from_vfs=self.reload_from_vfs,
        )

    def _emit_status(self, msg: str, timeout_ms: int = 4000) -> None:
        self._signals.status_message.emit(msg, timeout_ms)

    def _setup_ui(self) -> None:
        layout = QVBoxLayout(self)
        layout.setContentsMargins(20, 20, 20, 20)
        layout.setSpacing(12)

        self._stack = QStackedWidget(self)
        self._busy_panel = BusyLoadingPanel(
            self._stack,
            title="正在加载 PDF",
            subtitle="大文件可能需要几秒钟；界面就绪后将自动显示文档。",
            show_bar=True,
        )
        self._stack.addWidget(self._busy_panel)

        self._viewer = PdfViewerPanel(self._stack, mode_label="PDF 预览", show_open_external=True)
        self._viewer.set_open_external_handler(self._open_in_default_app)
        self._stack.addWidget(self._viewer)

        layout.addWidget(self._stack)
        self._stack.setCurrentWidget(self._busy_panel)

        QTimer.singleShot(0, self._begin_pdf_prepare)

    def _begin_pdf_prepare(self, data: bytes | None = None) -> None:
        if self._disposed:
            return
        if data is None:
            try:
                data = self._vfs.read_file_bytes(self._node_id)
            except Exception as exc:  # noqa: BLE001
                QMessageBox.warning(self, "打开失败", f"无法读取 PDF 文件:\n{exc}")
                self._stack.setCurrentWidget(self._viewer)
                return

        self._pdf_load_seq += 1
        seq = self._pdf_load_seq
        previous = self._pdf_prepare_worker
        if previous is not None:
            release_qthread(
                previous,
                wait_ms=2000,
                disconnect=(previous.finished_ok, previous.failed),
            )
        w = PdfPreviewPrepareWorker(data, filename_hint=self._display_name, parent=self)
        self._pdf_prepare_worker = w
        w.finished_ok.connect(lambda path, s=seq: self._on_pdf_temp_ready(path, s))
        w.failed.connect(lambda msg, s=seq: self._on_pdf_prepare_failed(msg, s))
        w.finished.connect(lambda worker=w: self._on_pdf_prepare_worker_finished(worker))
        attach_task_worker(self, w, name="准备 PDF 预览", workspace_bound=True)
        w.start()

    def _on_pdf_temp_ready(self, path_str: str, seq: int) -> None:
        path = Path(path_str)
        if seq != self._pdf_load_seq:
            try:
                path.unlink(missing_ok=True)
            except OSError:
                pass
            return

        load_error = self._viewer.load_pdf(path)
        if load_error != QPdfDocument.Error.None_:
            try:
                path.unlink(missing_ok=True)
            except OSError:
                pass
            QMessageBox.warning(
                self,
                "打开失败",
                self._viewer.build_load_error_message(load_error),
            )
            self._stack.setCurrentWidget(self._viewer)
            return

        if self._local_path is not None and self._local_path.exists() and path.resolve() != self._local_path.resolve():
            try:
                self._local_path.unlink()
            except OSError:
                pass
        self._local_path = path

        self._stack.setCurrentWidget(self._viewer)
        total = self._viewer.document().pageCount()
        self._viewer.set_status_text(f"当前文件: {self._display_name}，共 {total} 页")
        self._emit_status(f"已预览 PDF 文件: {self._display_name}")

    def _on_pdf_prepare_failed(self, message: str, seq: int) -> None:
        if seq != self._pdf_load_seq:
            return
        QMessageBox.warning(self, "打开失败", f"无法准备 PDF 临时文件:\n{message}")
        self._stack.setCurrentWidget(self._viewer)

    def _on_pdf_prepare_worker_finished(self, worker: PdfPreviewPrepareWorker) -> None:
        if worker is not self._pdf_prepare_worker:
            return
        self._pdf_prepare_worker = None

    def apply_external_commit(self, commit: ExternalEditCommit) -> None:
        """用已提交的外部保存刷新 PDF。代次更旧的结果直接忽略。"""
        if commit.generation < self._external_generation:
            return
        self._external_generation = commit.generation
        self._show_pdf_bytes(
            commit.data,
            source_path=self._host.find_external_temp_path_for_node(self._node_id),
        )

    def reload_from_vfs(self, *, source_path: Path | None = None) -> None:
        """VFS 已同步后，更新临时 PDF 并重新载入视图。"""
        try:
            data = self._vfs.read_file_bytes(self._node_id)
        except Exception as exc:  # noqa: BLE001
            QMessageBox.warning(self, "刷新失败", f"无法读取工作区文件:\n{exc}")
            self._stack.setCurrentWidget(self._viewer)
            return
        if source_path is None:
            source_path = self._host.find_external_temp_path_for_node(self._node_id)
        self._show_pdf_bytes(data, source_path=source_path)

    def _show_pdf_bytes(self, data: bytes, *, source_path: Path | None) -> None:
        self._stack.setCurrentWidget(self._busy_panel)
        if self._local_path is not None and self._local_path.exists():
            try:
                same_source = source_path is not None and self._local_path.resolve() == source_path.resolve()
            except OSError:
                same_source = False
            if not same_source:
                self._local_path.write_bytes(data)
            err = self._viewer.load_pdf(self._local_path)
            if err != QPdfDocument.Error.None_:
                QMessageBox.warning(self, "刷新失败", self._viewer.build_load_error_message(err))
                self._stack.setCurrentWidget(self._viewer)
                return
            self._stack.setCurrentWidget(self._viewer)
            self._emit_status("已从外部编辑更新 PDF", 3500)
            return
        self._local_path = None
        self._begin_pdf_prepare(data)

    def _open_in_default_app(self) -> None:
        # 统一走宿主的临时副本复用逻辑，避免同一节点落出多份临时文件
        self._host.open_node_with_system_default(
            self._node_id, filename=self._display_name, prefix="fx_pdf_"
        )

    def prepare_destroy(self) -> None:
        """``deleteLater`` 关页时停掉准备线程并删临时 PDF。可重复调用。"""
        if self._disposed:
            return
        self._disposed = True
        self._pdf_load_seq += 1
        worker = self._pdf_prepare_worker
        self._pdf_prepare_worker = None
        if worker is not None:
            release_qthread(
                worker,
                wait_ms=5000,
                disconnect=(worker.finished_ok, worker.failed),
            )
        if self._local_path is not None:
            self._host.unregister_external_temp_path(self._local_path)
            if self._local_path.exists():
                try:
                    self._local_path.unlink()
                except OSError:
                    pass
            self._local_path = None

    def closeEvent(self, event) -> None:  # type: ignore[override]
        self.prepare_destroy()
        super().closeEvent(event)


__all__ = ["PdfPreviewTab"]
