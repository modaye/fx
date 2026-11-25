"""工具栏上的工作空间文件筛选框：输入去抖后自动打开结果 Tab，回车立即提交。

去抖与「空关键字」提示属于输入框自己的交互细节，放在控件内，主窗口只保留打开 Tab 的能力。
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Protocol

from PySide6.QtCore import QTimer
from PySide6.QtWidgets import QLineEdit, QWidget

if TYPE_CHECKING:
    from fx.ui.components.status_bar import AppStatusBar

_DEBOUNCE_MS = 250


class WorkspaceFilterHost(Protocol):
    """筛选框需要的宿主能力。"""

    @property
    def status_bar(self) -> AppStatusBar:
        """提示用状态栏。"""

    def open_workspace_filter_tab(self, query: str) -> None:
        """打开（或复用）筛选结果 Tab。"""


class WorkspaceFilterBox(QLineEdit):
    """按名称筛选工作空间内文件与文件夹的输入框。"""

    def __init__(self, host: WorkspaceFilterHost, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._host = host
        self.setObjectName("workspaceFilterEdit")
        self.setPlaceholderText("筛选工作空间文件…")
        self.setClearButtonEnabled(True)
        self.setFixedWidth(220)
        self.setToolTip("按名称筛选工作空间内文件与文件夹；回车打开筛选结果 Tab")
        self._debounce = QTimer(self)
        self._debounce.setSingleShot(True)
        self._debounce.setInterval(_DEBOUNCE_MS)
        self._debounce.timeout.connect(self._flush)
        self.textChanged.connect(self._schedule_flush)
        self.returnPressed.connect(self._submit)

    def _schedule_flush(self, _text: str) -> None:
        self._debounce.start()

    def _flush(self) -> None:
        query = self.text().strip()
        if query:
            self._host.open_workspace_filter_tab(query)

    def _submit(self) -> None:
        self._debounce.stop()
        query = self.text().strip()
        if not query:
            self._host.status_bar.show_info("请输入筛选关键字", 2000)
            return
        self._host.open_workspace_filter_tab(query)


__all__ = ["WorkspaceFilterBox", "WorkspaceFilterHost"]
