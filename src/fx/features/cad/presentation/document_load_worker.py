"""后台线程准备 CAD 图纸：把 VFS 字节落盘并读出 ``cadcore`` 文档句柄。

## 为什么必须离主线程

实测真实图纸（1.36MB / 13,886 实体）纯读盘约 660ms，直接把 UI 卡住。
落盘与解析都在本线程完成；只有「装进画布并缩放到范围」留在主线程，
因为 ``CadCanvas.set_document`` 会立刻计算视图变换并触发重绘，属于 Qt 对象操作。
"""

from __future__ import annotations

from pathlib import Path

from PySide6.QtCore import QThread, Signal
from loguru import logger

from fx.features.cad.application.api import (
    CadDocumentLoader,
    cad_bytes_digest,
    remember_cad_document,
    take_cached_cad_document,
)
from fx.core.vfs.service import VirtualFsService
from fx.presentation.adapters.qt_task_worker import TaskBoundMixin


class CadDocumentLoadWorker(QThread, TaskBoundMixin):
    """在后台把节点字节落成临时文件，并用 ``cadcore`` 打开为文档句柄。"""

    finished_ok = Signal(object, str)
    """成功时携带 ``(CadDocument, 本地临时路径)``。"""

    failed = Signal(str)
    """失败时携带面向用户的中文说明。"""

    def __init__(
        self,
        vfs: VirtualFsService,
        node_id: str,
        filename: str,
        loader: CadDocumentLoader,
        parent: QThread | None = None,
        data: bytes | None = None,
    ) -> None:
        super().__init__(parent)
        self._vfs = vfs
        self._node_id = node_id
        self._filename = filename
        self._loader = loader
        self._data = data
        self.source_digest = ""

    def run(self) -> None:  # type: ignore[override]
        try:
            if self._data is not None:
                path = self._loader.materialize_bytes(self._node_id, self._filename, self._data)
                payload = self._data
            else:
                path = self._loader.materialize(self._node_id, self._filename)
                payload = path.read_bytes()
            digest = cad_bytes_digest(payload)
            self.source_digest = digest
            document = take_cached_cad_document(digest)
            if document is None:
                document = self._open_document(path)
            if self.is_cancel_requested():
                # 用户已关闭页签：不交付结果，让 Tab 自行清理临时文件。
                if document is not None:
                    remember_cad_document(digest, document)
                self.note_cancelled()
                return
            self.note_success(document)
            self.finished_ok.emit(document, str(path))
        except Exception as exc:  # noqa: BLE001
            if self.is_cancel_requested():
                self.note_cancelled()
                return
            logger.exception("CAD 图纸加载失败: node_id={} file={!r}", self._node_id, self._filename)
            message = self._describe_failure(exc)
            self.note_failure(message)
            self.failed.emit(message)

    @staticmethod
    def _open_document(path: Path) -> object:
        """调用 ``cadcore`` 打开图纸；导入失败时抛出可读异常。"""
        try:
            import cadcore  # noqa: PLC0415 - 延迟导入，保证缺少依赖时不影响应用启动
        except Exception as exc:  # noqa: BLE001
            msg = "缺少 cadcore 扩展模块，无法读取 DWG/DXF"
            raise RuntimeError(msg) from exc

        try:
            return cadcore.CadDocument.open(str(path))
        except Exception as exc:  # noqa: BLE001
            msg = f"无法解析图纸内容：{type(exc).__name__}: {exc}"
            raise ValueError(msg) from exc

    @staticmethod
    def _describe_failure(exc: BaseException) -> str:
        """把异常转成面向用户的简短说明，不泄露临时路径。"""
        text = str(exc).strip()
        if isinstance(exc, FileNotFoundError):
            return "找不到图纸文件或其临时副本已失效。"
        if isinstance(exc, ValueError) and text:
            return text
        if isinstance(exc, RuntimeError) and text:
            return text
        return f"打开图纸失败：{type(exc).__name__}"


__all__ = ["CadDocumentLoadWorker"]
