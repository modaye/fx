"""纯文本节点的编辑页。外部程序保存后按提交代次刷新。"""

from __future__ import annotations

from PySide6.QtWidgets import QPlainTextEdit, QVBoxLayout, QWidget

from fx.core.external_edit.types import ExternalEditCommit
from fx.core.vfs.service import VirtualFsService
from fx.core.events.workspace_types import (
    NodeContentChanged,
    Origin,
    Topic,
    origin,
)
from fx.ui.external_edit_client import ExternalEditClient

__all__ = ["TextEditorTab"]


class TextEditorTab(QWidget):
    """单文件文本 Tab（UTF-8，容错解码）。"""

    def __init__(self, node_id: str, vfs: VirtualFsService, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._node_id = node_id
        self._vfs = vfs
        self._dirty = False
        self._content_subscription = None
        layout = QVBoxLayout(self)
        self._editor = QPlainTextEdit(self)
        layout.addWidget(self._editor)
        try:
            raw = vfs.read_file_bytes(node_id)
            text = raw.decode("utf-8", errors="replace")
        except Exception:  # noqa: BLE001
            text = ""
        self._editor.setPlainText(text)
        self._editor.textChanged.connect(self._on_text_changed)
        self._dirty = False
        self._external_generation = 0
        external_edits = getattr(parent, "external_edits", None) if parent is not None else None
        app_signals = getattr(parent, "signals", None) if parent is not None else None
        if external_edits is not None:
            self._external_edit_client = ExternalEditClient(
                external_edits,
                node_id,
                self.apply_external_commit,
                self,
                signals=app_signals,
                reload_from_vfs=self.reload_from_vfs,
            )
        host_events = getattr(parent, "workspace_events", None) if parent is not None else None
        if host_events is not None:
            # 自己刚保存、或外部保存已由 ExternalEditClient 用提交字节刷新过的，都不再重读。
            self._content_subscription = host_events.subscribe(
                owner=self,
                slot=self._on_content_changed,
                topics={Topic.CONTENT},
                node_ids={node_id},
                ignore_origins={Origin.TEXT_SAVE, Origin.EXTERNAL_EXCEL},
                coalesce_ms=150,
            )

    def _on_content_changed(self, event: object) -> None:
        """工作区里这一节点被别的路径改写：重读文件。"""
        if isinstance(event, NodeContentChanged):
            self.reload_from_vfs()

    def _on_text_changed(self) -> None:
        self._dirty = True

    @property
    def node_id(self) -> str:
        return self._node_id

    @property
    def is_dirty(self) -> bool:
        return self._dirty

    def mark_clean(self) -> None:
        self._dirty = False

    def save(self) -> None:
        data = self._editor.toPlainText().encode("utf-8")
        with origin(Origin.TEXT_SAVE):
            self._vfs.write_file_bytes(self._node_id, data)
        self.mark_clean()

    def apply_external_commit(self, commit: ExternalEditCommit) -> None:
        """外部保存已写入工作区。用提交里的字节刷新，不再次读取文件。"""
        if commit.generation < self._external_generation:
            return
        self._external_generation = commit.generation
        self._editor.setPlainText(commit.data.decode("utf-8", errors="replace"))
        self.mark_clean()

    def reload_from_vfs(self) -> None:
        """工作区里这一节点被批量生成等路径改写后，重新读入编辑器。"""
        try:
            raw = self._vfs.read_file_bytes(self._node_id)
            self._editor.setPlainText(raw.decode("utf-8", errors="replace"))
            self.mark_clean()
        except Exception:  # noqa: BLE001, S110
            pass
