"""后台线程解析奥维地图。

``.ovobj`` 要逐字节扫描坐标头。真实样本约 1.3MB、二十万个点，
放在主线程会卡住界面。解析完成后只把 :class:`MapDocument` 交回主线程绘制。
"""

from __future__ import annotations

from loguru import logger
from PySide6.QtCore import QObject, QThread, Signal

from fx.features.map.application.api import OvitalMapError, read_ovital_bytes
from fx.core.vfs.service import VirtualFsService
from fx.presentation.adapters.qt_task_worker import TaskBoundMixin

__all__ = ["OvitalMapLoadWorker"]


class OvitalMapLoadWorker(QThread, TaskBoundMixin):
    """在后台读出节点字节并解析成地图文档。"""

    finished_ok = Signal(object, object)
    """成功时携带 ``(MapDocument, 原始字节)``。

    原始字节要一起带回来：标注写回 KML 时需要在**原始文件**上追加，
    而不是在解析后的模型上重建——重建会丢掉奥维的扩展标签和命名空间。
    """

    failed = Signal(str)
    """失败时携带面向用户的中文说明。"""

    def __init__(
        self,
        vfs: VirtualFsService | None,
        node_id: str,
        filename: str,
        parent: QObject | None = None,
        data: bytes | None = None,
    ) -> None:
        super().__init__(parent)
        self._vfs = vfs
        self._node_id = node_id
        self._filename = filename
        self._data = data

    def run(self) -> None:  # type: ignore[override]
        try:
            # 主线程应当先取好快照再传 data。只有在确实没给字节时才回读，
            # 且那时必须没有 vfs——工作线程不碰主线程的 SQLAlchemy 会话。
            if self._data is not None:
                data = self._data
            elif self._vfs is not None:
                data = self._vfs.read_file_bytes(self._node_id)
            else:
                raise RuntimeError("没有可解析的地图字节")
            if self.is_cancel_requested():
                self.note_cancelled()
                return
            document = read_ovital_bytes(
                data,
                filename=self._filename,
                should_stop=self.is_cancel_requested,
            )
            if self.is_cancel_requested():
                self.note_cancelled()
                return
            self.note_success(document)
            self.finished_ok.emit(document, data)
        except Exception as exc:  # noqa: BLE001
            if self.is_cancel_requested():
                self.note_cancelled()
                return
            logger.exception("奥维地图加载失败: node_id={} file={!r}", self._node_id, self._filename)
            message = _describe_failure(exc)
            self.note_failure(message)
            self.failed.emit(message)


def _describe_failure(exc: BaseException) -> str:
    """把异常收成短句。读取错误的原文已经是中文，其它异常不带路径。"""
    if isinstance(exc, OvitalMapError):
        text = str(exc).strip()
        return text or "无法读取这份奥维地图。"
    if isinstance(exc, FileNotFoundError):
        return "找不到地图文件。"
    return f"打开地图失败：{type(exc).__name__}"
