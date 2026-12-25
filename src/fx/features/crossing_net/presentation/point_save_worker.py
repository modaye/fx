"""跨越封网点位写盘的后台线程。

点位表结构已经齐时只改目标坐标格，不必整本打开。界面只把刚读到的字节和坐标交给线程，
线程算出新工作簿字节，再由主线程写回工作区，避免拾取一个坐标就卡住窗口。
"""

from __future__ import annotations

from PySide6.QtCore import QObject, QThread, Signal
from loguru import logger

from fx.features.crossing_net.domain.crossing_net import CrossingNetPrefs, CrossingPointKind, XY
from fx.features.crossing_net.application.api import CrossingPointsTable, build_crossing_point_bytes
from fx.presentation.adapters.qt_task_worker import TaskBoundMixin


class CrossingPointSaveWorker(QThread, TaskBoundMixin):
    """把「工作簿字节 + 一个坐标」算成新的工作簿字节，不碰工作区。"""

    finished_ok = Signal(object, bytes)
    """参数为 ``(CrossingPointsTable, 新工作簿字节)``。"""

    failed = Signal(str)

    def __init__(
        self,
        data: bytes,
        filename: str,
        span_name: str,
        kind: CrossingPointKind,
        point: XY,
        prefs: CrossingNetPrefs,
        parent: QObject | None = None,
    ) -> None:
        super().__init__(parent)
        self._data = data
        self._filename = filename
        self._span_name = span_name
        self._kind = kind
        self._point = point
        self._prefs = prefs

    def run(self) -> None:  # type: ignore[override]
        try:
            if self.is_cancel_requested():
                self.note_cancelled()
                return
            table, saved = build_crossing_point_bytes(
                self._data,
                self._filename,
                self._span_name,
                self._kind,
                self._point,
                self._prefs,
            )
        except Exception as exc:  # noqa: BLE001
            logger.exception("[crossing-net] 后台写入点位失败")
            self.note_failure(str(exc))
            self.failed.emit(str(exc))
            return
        if self.is_cancel_requested():
            self.note_cancelled()
            return
        self.note_success(saved)
        self.finished_ok.emit(table, saved)


__all__ = ["CrossingPointSaveWorker"]
