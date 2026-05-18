"""
左侧 VFS 目录树视图：在保留行内节点拖放（Move）重排的前提下，支持从系统拖入文件/文件夹导入。
"""

from __future__ import annotations

import logging
from pathlib import Path

from loguru import logger
from PySide6.QtCore import Qt
from PySide6.QtGui import QDragEnterEvent, QDragMoveEvent, QDropEvent
from PySide6.QtWidgets import QTreeView, QWidget

from fx.ui.sidebar_tree_debug import sidebar_tree_debug_enabled
from fx.ui.tree_model import MIME_NODE_ID, MIME_NODE_IDS

_LOG = logging.getLogger(__name__)


class VfsDropTreeView(QTreeView):
    """
    当剪贴板 MIME 含 ``application/x-fx-node-id`` 时走默认行为（模型内 Move）；
    当含 ``text/uri-list`` / 本地 ``QUrl`` 时由宿主解析落点并启动与菜单一致的本地导入流程。
    """

    def __init__(self, host: QWidget, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._host = host

    @staticmethod
    def _local_paths_from_mime(mime) -> list[Path]:
        if not mime.hasUrls():
            return []
        out: list[Path] = []
        for u in mime.urls():
            if not u.isLocalFile():
                continue
            p = Path(u.toLocalFile())
            try:
                p = p.resolve()
            except OSError:
                continue
            if p.exists():
                out.append(p)
        return out

    def dragEnterEvent(self, event: QDragEnterEvent) -> None:
        md = event.mimeData()
        if sidebar_tree_debug_enabled():
            fmts = md.formats() if md is not None else []
            logger.debug("VfsDropTreeView.dragEnterEvent formats={}", list(fmts))
        if self.model() is not None and (md.hasFormat(MIME_NODE_IDS) or md.hasFormat(MIME_NODE_ID)):
            super().dragEnterEvent(event)
            return
        paths = self._local_paths_from_mime(md)
        if paths and self.model() is not None:
            event.setDropAction(Qt.DropAction.CopyAction)
            event.accept()
            return
        super().dragEnterEvent(event)

    def dragMoveEvent(self, event: QDragMoveEvent) -> None:
        md = event.mimeData()
        if self.model() is not None and (md.hasFormat(MIME_NODE_IDS) or md.hasFormat(MIME_NODE_ID)):
            super().dragMoveEvent(event)
            return
        paths = self._local_paths_from_mime(md)
        if paths and self.model() is not None:
            event.setDropAction(Qt.DropAction.CopyAction)
            event.accept()
            return
        super().dragMoveEvent(event)

    def dropEvent(self, event: QDropEvent) -> None:
        md = event.mimeData()
        if self.model() is not None and (md.hasFormat(MIME_NODE_IDS) or md.hasFormat(MIME_NODE_ID)):
            super().dropEvent(event)
            return
        paths = self._local_paths_from_mime(md)
        if sidebar_tree_debug_enabled():
            logger.debug("VfsDropTreeView.dropEvent external_paths={}", paths)
        if not paths or self.model() is None:
            super().dropEvent(event)
            return
        event.setDropAction(Qt.DropAction.CopyAction)
        idx = self.indexAt(event.position().toPoint())
        resolver = getattr(self._host, "folder_id_for_tree_external_drop", None)
        parent_id = resolver(idx) if callable(resolver) else None
        if parent_id is None:
            from fx.services.virtual_fs import ROOT_NODE_ID

            parent_id = ROOT_NODE_ID
        runner = getattr(self._host, "run_external_paths_import", None)
        if callable(runner):
            try:
                runner(paths, parent_id)
            except Exception:  # noqa: BLE001
                _LOG.exception("拖放导入失败")
        event.accept()


__all__ = ["VfsDropTreeView"]
