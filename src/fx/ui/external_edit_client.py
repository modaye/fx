"""预览订阅外部编辑服务。只刷新自己的节点，并带上提交代次。"""

from __future__ import annotations

from collections.abc import Callable

from PySide6.QtCore import QObject

from fx.core.external_edit.types import ExternalEditCommit
from fx.presentation.adapters.qt_external_edit import ExternalEditService
from fx.ui.signals import AppSignals

__all__ = ["ExternalEditClient"]


class ExternalEditClient(QObject):
    """把服务的提交结果交给对应预览。批量生成等非外部保存仍走工作区重读。"""

    def __init__(
        self,
        service: ExternalEditService,
        node_id: str,
        apply_commit: Callable[[ExternalEditCommit], None],
        parent: QObject,
        *,
        signals: AppSignals | None = None,
        reload_from_vfs: Callable[[], None] | None = None,
    ) -> None:
        super().__init__(parent)
        self._node_id = node_id
        self._apply_commit = apply_commit
        self._reload_from_vfs = reload_from_vfs
        service.committed.connect(self._on_committed)
        if signals is not None and reload_from_vfs is not None:
            signals.external_content_changed.connect(self._on_vfs_node_changed)

    def _on_committed(self, commit: object) -> None:
        if not isinstance(commit, ExternalEditCommit):
            return
        if commit.node_id != self._node_id:
            return
        self._apply_commit(commit)

    def _on_vfs_node_changed(self, node_id: str) -> None:
        if node_id != self._node_id or self._reload_from_vfs is None:
            return
        self._reload_from_vfs()
