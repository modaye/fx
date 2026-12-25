"""跨越封网点位表的后台解析。

外部 Excel 保存后，面板要在界面线程刷新点位按钮。真实 ``date.xlsx`` 约 11MB，
整本解析冷读约 1.4 秒，放在界面线程会让窗口明显卡住。

## 为什么只把解析放进线程

``VirtualFsService`` 背后是一个主线程持有的 SQLAlchemy ``Session``，
在工作线程里调 ``read_file_bytes`` 会跨线程使用同一个会话。因此读字节留在
界面线程（约几十毫秒），只把耗时的 XML 解析交给本线程。
"""

from __future__ import annotations

from PySide6.QtCore import QObject, QThread, Signal
from loguru import logger

from fx.features.crossing_net.domain.crossing_net import CrossingNetPrefs
from fx.features.crossing_net.application.api import CrossingPointsTable, read_points_from_bytes
from fx.presentation.adapters.qt_task_worker import TaskBoundMixin

__all__ = ["CrossingPointsReloadWorker"]


class CrossingPointsReloadWorker(QThread, TaskBoundMixin):
    """把已经读出的工作簿字节解析成点位表。不碰工作区会话。"""

    finished_ok = Signal(object, int)
    """参数为 ``(CrossingPointsTable, generation)``。代次用于丢弃过期结果。"""

    failed = Signal(str)

    def __init__(
        self,
        data: bytes,
        filename: str,
        span_name: str,
        prefs: CrossingNetPrefs,
        generation: int,
        parent: QObject | None = None,
    ) -> None:
        super().__init__(parent)
        self._data = data
        self._filename = filename
        self._span_name = span_name
        self._prefs = prefs
        self._generation = generation

    def run(self) -> None:  # type: ignore[override]
        try:
            table = read_points_from_bytes(self._data, self._filename, self._span_name, self._prefs)
        except Exception as exc:  # noqa: BLE001
            if self.is_cancel_requested():
                self.note_cancelled()
                return
            logger.exception("[crossing-net] 后台解析点位失败")
            self.note_failure(str(exc))
            self.failed.emit(str(exc))
            return
        if self.is_cancel_requested():
            self.note_cancelled()
            return
        self.note_success(table)
        self.finished_ok.emit(table, self._generation)
