"""工作表预览的后台加载编排：排队、作废过期结果、把半表与整表交回表格页。

大表先在后台读出前若干行（``preview_ready``）让界面可用，整表到达后再换一次
（``finished_ok``）。同一页可能连续触发多次加载——切表、外部保存、重新读取工作区——
所以每次加载都带一个递增序号，只有仍是最新的那一次才允许绑回界面；外部保存另用
服务分配的代次校验，避免旧线程用旧字节盖掉新提交。
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Protocol

from PySide6.QtCore import QTimer
from PySide6.QtWidgets import QMessageBox

from fx.presentation.adapters.qt_task_runtime import attach_task_worker
from fx.presentation.adapters.qt_task_worker import request_worker_cancel
from fx.presentation.adapters.qt_worker_lifecycle import release_qthread
from fx.ui.workers.spreadsheet_preview_load_worker import SpreadsheetPreviewLoadWorker

if TYPE_CHECKING:
    from PySide6.QtWidgets import QWidget

_STATUS_MS = 3000


class PreviewLoadSink(Protocol):
    """加载器需要从表格页读取的字节上下文，以及结果绑回界面的入口。"""

    @property
    def file_name(self) -> str:
        """文件名，决定解析引擎与扩展名提示。"""

    @property
    def file_format(self) -> str:
        """小写扩展名，例如 ``.xlsx``。"""

    @property
    def raw_bytes(self) -> bytes:
        """本次加载使用的工作区字节快照。"""

    def anchor(self) -> QWidget:
        """线程父对象与错误提示框的宿主。"""

    def emit_status(self, message: str, timeout_ms: int) -> None:
        """状态栏短消息。"""

    def show_busy(self) -> None:
        """切到等待页。"""

    def show_content(self) -> None:
        """切回表格内容页。"""

    def bind_preview(self, df: object, sheet_name: str, *, complete: bool, source_sha256: str) -> None:
        """把解析出的表绑到模型上；``complete=False`` 表示只是前若干行的快照。"""

    def accepts_external_generation(self, generation: int | None) -> bool:
        """外部保存代次仍是当前值时才允许绑回界面。"""


class SpreadsheetPreviewLoader:
    """持有加载序号与后台线程；表格页只需在回调里绑数据。"""

    def __init__(self, sink: PreviewLoadSink) -> None:
        self._sink = sink
        self._seq = 0
        self._worker: SpreadsheetPreviewLoadWorker | None = None
        self._retired: list[SpreadsheetPreviewLoadWorker] = []

    def start(
        self,
        sheet_name: str,
        *,
        keep_visible: bool = False,
        external_generation: int | None = None,
    ) -> None:
        """排队开始一次加载；期间的新请求会抢占，只有最后一次会绑回界面。"""
        if not keep_visible:
            self._sink.show_busy()
        self._interrupt_running()
        self._seq += 1
        # 这一次序号就是即将开始的加载。旧结果序号对不上，不能再绑回界面。
        seq = self._seq
        raw = self._sink.raw_bytes
        QTimer.singleShot(
            0,
            lambda sn=sheet_name, s=seq, payload=raw, ext=external_generation: self._spawn(
                sn, s, payload, ext
            ),
        )

    def invalidate_pending(self) -> None:
        """作废已经排队的加载（例如外部提交到了但表名还没就绪）。"""
        self._seq += 1

    def shutdown(self) -> None:
        """作废全部在途结果并等线程退出，供 Tab 销毁前调用。"""
        self._seq += 1
        workers = [item for item in (self._worker, *self._retired) if item is not None]
        self._worker = None
        self._retired = []
        for worker in workers:
            release_qthread(
                worker,
                wait_ms=5000,
                disconnect=(worker.preview_ready, worker.finished_ok, worker.failed),
            )

    def _spawn(
        self,
        sheet_name: str,
        seq: int,
        raw: bytes,
        external_generation: int | None,
    ) -> None:
        if seq != self._seq:
            return
        if getattr(self._sink, "destroyed_for_reload", False):
            return
        self._interrupt_running()
        sink = self._sink
        worker = SpreadsheetPreviewLoadWorker(
            raw,
            file_name=sink.file_name,
            sheet_name=sheet_name,
            file_format=sink.file_format,
            parent=sink.anchor(),
        )
        self._worker = worker
        worker.preview_ready.connect(
            lambda df, s=seq, sn=sheet_name, ext=external_generation: self._on_preview_ready(
                df, s, sn, ext
            )
        )
        worker.finished_ok.connect(
            lambda df, s=seq, sn=sheet_name, w=worker, ext=external_generation: self._on_loaded_ok(
                df, s, sn, w.source_sha256, ext
            )
        )
        worker.failed.connect(
            lambda err, s=seq, ext=external_generation: self._on_failed(err, s, ext)
        )
        worker.finished.connect(lambda w=worker: self._on_worker_finished(w))
        attach_task_worker(
            sink.anchor(),
            worker,
            name="加载表格预览",
            workspace_bound=True,
        )
        worker.start()

    def _on_preview_ready(
        self,
        df: object,
        seq: int,
        sheet_name: str,
        external_generation: int | None,
    ) -> None:
        """大表的前几行已经可读。整表仍在后台继续解析。"""
        if not self._accepts(seq, external_generation):
            return
        sink = self._sink
        sink.bind_preview(df, sheet_name, complete=False, source_sha256="")
        sink.emit_status(f"已显示前 {len(df) if hasattr(df, '__len__') else 0} 行，其余仍在加载", _STATUS_MS)
        if seq == self._seq:
            sink.show_content()

    def _on_loaded_ok(
        self,
        df: object,
        seq: int,
        sheet_name: str,
        source_sha256: str,
        external_generation: int | None,
    ) -> None:
        if not self._accepts(seq, external_generation):
            return
        sink = self._sink
        try:
            sink.bind_preview(df, sheet_name, complete=True, source_sha256=source_sha256)
            sink.emit_status(f"已加载: {sink.file_name} / {sheet_name}", _STATUS_MS)
        except Exception as e:  # noqa: BLE001
            QMessageBox.warning(sink.anchor(), "加载失败", f"无法加载数据:\n{e}")
        finally:
            if seq == self._seq:
                sink.show_content()

    def _on_failed(self, err: str, seq: int, external_generation: int | None) -> None:
        if not self._accepts(seq, external_generation):
            return
        sink = self._sink
        QMessageBox.warning(sink.anchor(), "加载失败", f"无法加载数据:\n{err}")
        sink.show_content()

    def _on_worker_finished(self, worker: SpreadsheetPreviewLoadWorker) -> None:
        if worker is not self._worker:
            # 旧的整表读取结束时，不能清掉已经为外部更新启动的下一次加载。
            return
        self._worker = None

    def _accepts(self, seq: int, external_generation: int | None) -> bool:
        return seq == self._seq and self._sink.accepts_external_generation(external_generation)

    def _interrupt_running(self) -> None:
        running = self._worker
        self._worker = None
        if running is None:
            return
        if running.isRunning():
            request_worker_cancel(running)
            self._retired.append(running)
            running.finished.connect(lambda w=running: self._forget_retired(w))
        else:
            running.deleteLater()

    def _forget_retired(self, worker: SpreadsheetPreviewLoadWorker) -> None:
        if worker in self._retired:
            self._retired.remove(worker)


__all__ = ["PreviewLoadSink", "SpreadsheetPreviewLoader"]
