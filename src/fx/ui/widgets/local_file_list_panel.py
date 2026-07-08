"""本机文件列表：左侧拖放区 + 右侧已选文件（有文件时才显示）。"""

from __future__ import annotations

from collections.abc import Callable, Iterable, Sequence
from pathlib import Path

from PySide6.QtCore import Qt, Signal
from PySide6.QtWidgets import (
    QAbstractItemView,
    QFrame,
    QHBoxLayout,
    QLabel,
    QListWidget,
    QListWidgetItem,
    QPushButton,
    QSizePolicy,
    QVBoxLayout,
    QWidget,
)

from fx.ui.dialogs.local_path_picker import pick_local_files
from fx.ui.widgets.file_drop_zone import FileDropZone, local_paths_from_mime


class LocalFileListPanel(QFrame):
    """
    顶部文件区：左侧拖放/选择；右侧管理已选文件（无文件或清空后隐藏）。

    ``accept_path`` 用于按扩展名等过滤；合并类操作可开启 ``reorder_enabled`` 以调整顺序。
    """

    files_changed = Signal()

    _SIDE_MIN_WIDTH = 260
    _SIDE_MAX_WIDTH = 320

    def __init__(
        self,
        *,
        drop_prompt: str,
        drop_subtitle: str | None = None,
        browse_title: str,
        file_filter: str,
        accept_path: Callable[[Path], bool],
        reorder_enabled: bool = False,
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self._browse_title = browse_title
        self._file_filter = file_filter
        self._accept_path = accept_path
        self._paths: list[Path] = []

        self.setObjectName("localFileListPanel")
        self.setFrameShape(QFrame.Shape.NoFrame)
        self.setMinimumHeight(160)

        layout = QHBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(12)

        self._drop_zone = FileDropZone(
            drop_prompt,
            subtitle=drop_subtitle,
            accept_path=accept_path,
            parent=self,
        )
        self._drop_zone.setSizePolicy(
            QSizePolicy.Policy.Expanding,
            QSizePolicy.Policy.Expanding,
        )
        self._drop_zone.clicked.connect(self._on_browse)
        self._drop_zone.files_dropped.connect(self._on_files_dropped)
        layout.addWidget(self._drop_zone, stretch=1)

        self._side_panel = QFrame(self)
        self._side_panel.setObjectName("localFileListSide")
        self._side_panel.setMinimumWidth(self._SIDE_MIN_WIDTH)
        self._side_panel.setMaximumWidth(self._SIDE_MAX_WIDTH)
        self._side_panel.hide()

        side_layout = QVBoxLayout(self._side_panel)
        side_layout.setContentsMargins(12, 12, 12, 12)
        side_layout.setSpacing(8)

        header_row = QHBoxLayout()
        self._list_header = QLabel("已选文件", self._side_panel)
        self._list_header.setProperty("heading", True)
        header_row.addWidget(self._list_header)
        header_row.addStretch()
        self._count_label = QLabel(self._side_panel)
        self._count_label.setProperty("secondary", True)
        header_row.addWidget(self._count_label)
        side_layout.addLayout(header_row)

        self._list = QListWidget(self._side_panel)
        self._list.setObjectName("localFileList")
        self._list.setSelectionMode(QAbstractItemView.SelectionMode.ExtendedSelection)
        if reorder_enabled:
            self._list.setDragDropMode(QAbstractItemView.DragDropMode.InternalMove)
            self._list.setDefaultDropAction(Qt.DropAction.MoveAction)
            self._list.setToolTip("可拖动条目调整合并顺序")
        else:
            self._list.setDragDropMode(QAbstractItemView.DragDropMode.NoDragDrop)
        side_layout.addWidget(self._list, stretch=1)

        btn_row = QHBoxLayout()
        self._btn_remove = QPushButton("移除")
        self._btn_remove.clicked.connect(self._on_remove_selected)
        btn_row.addWidget(self._btn_remove)

        self._btn_clear = QPushButton("清空")
        self._btn_clear.clicked.connect(self.clear_files)
        btn_row.addWidget(self._btn_clear)
        side_layout.addLayout(btn_row)

        layout.addWidget(self._side_panel)

        self._list.model().rowsMoved.connect(self._on_rows_moved)  # type: ignore[union-attr]

    def paths(self) -> list[Path]:
        """当前列表顺序下的文件路径。"""
        if self._list.dragDropMode() == QAbstractItemView.DragDropMode.InternalMove:
            out: list[Path] = []
            for i in range(self._list.count()):
                item = self._list.item(i)
                if item is None:
                    continue
                p = item.data(Qt.ItemDataRole.UserRole)
                if isinstance(p, Path):
                    out.append(p)
            return out
        return list(self._paths)

    def set_paths(self, paths: Sequence[Path]) -> None:
        """替换列表内容（去重并保持给定顺序）。"""
        self._paths = []
        seen: set[Path] = set()
        for raw in paths:
            p = raw.resolve()
            if p in seen or not self._accept_path(p):
                continue
            seen.add(p)
            self._paths.append(p)
        self._rebuild_list()
        self.files_changed.emit()

    def clear_files(self) -> None:
        self._paths.clear()
        self._list.clear()
        self._sync_side_visibility()
        self.files_changed.emit()

    def add_paths(self, paths: Iterable[Path]) -> int:
        """追加路径；返回实际新增数量。"""
        added = 0
        seen = {p.resolve() for p in self._paths}
        for raw in paths:
            p = raw.resolve()
            if p in seen or not self._accept_path(p):
                continue
            seen.add(p)
            self._paths.append(p)
            added += 1
        if added:
            self._rebuild_list()
            self.files_changed.emit()
        return added

    def set_enabled(self, enabled: bool) -> None:
        self._drop_zone.set_zone_enabled(enabled)
        self._btn_remove.setEnabled(enabled)
        self._btn_clear.setEnabled(enabled)
        self._list.setEnabled(enabled)

    def _on_files_dropped(self, paths: list) -> None:
        self.add_paths(paths)

    def _sync_side_visibility(self) -> None:
        has_files = bool(self._paths)
        self._side_panel.setVisible(has_files)
        if has_files:
            self._count_label.setText(f"{len(self._paths)} 个")

    def _rebuild_list(self) -> None:
        self._list.clear()
        for p in self._paths:
            item = QListWidgetItem(p.name)
            item.setToolTip(str(p))
            item.setData(Qt.ItemDataRole.UserRole, p)
            self._list.addItem(item)
        self._sync_side_visibility()

    def _on_browse(self) -> None:
        picked = pick_local_files(
            self,
            self._browse_title,
            file_filter=self._file_filter,
        )
        if picked:
            self.add_paths(picked)

    def _on_remove_selected(self) -> None:
        rows = sorted((i.row() for i in self._list.selectedIndexes()), reverse=True)
        if not rows:
            return
        for row in rows:
            self._list.takeItem(row)
        self._paths = self.paths()
        self._sync_side_visibility()
        self.files_changed.emit()

    def _on_rows_moved(self, *args) -> None:
        del args
        self._paths = self.paths()
        self.files_changed.emit()


__all__ = ["LocalFileListPanel", "local_paths_from_mime"]
