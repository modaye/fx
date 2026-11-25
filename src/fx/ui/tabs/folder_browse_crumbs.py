"""文件夹浏览顶栏的面包屑：可横向滚动的路径按钮，点击跳转到对应目录。

仅负责控件搭建与重建，路径解析在 :mod:`fx.ui.tabs.folder_browse_nav`。
"""

from __future__ import annotations

from collections.abc import Callable, Sequence

from PySide6.QtCore import Qt
from PySide6.QtWidgets import (
    QFrame,
    QHBoxLayout,
    QLabel,
    QPushButton,
    QScrollArea,
    QSizePolicy,
    QWidget,
)

__all__ = ["FolderBreadcrumbs"]


class FolderBreadcrumbs:
    """持有一个横向滚动的面包屑容器；``rebuild`` 时重建按钮并保持右对齐留白。"""

    def __init__(self, parent: QWidget) -> None:
        self.scroll = QScrollArea(parent)
        self.scroll.setObjectName("folderBrowseCrumbScroll")
        self.scroll.setFrameShape(QFrame.Shape.NoFrame)
        self.scroll.setWidgetResizable(True)
        self.scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAsNeeded)
        self.scroll.setVerticalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.scroll.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
        self.scroll.setFixedHeight(30)
        self.scroll.setFocusPolicy(Qt.FocusPolicy.NoFocus)

        self.inner = QWidget()
        self.inner.setSizePolicy(QSizePolicy.Policy.MinimumExpanding, QSizePolicy.Policy.Fixed)
        self._layout = QHBoxLayout(self.inner)
        self._layout.setContentsMargins(0, 0, 0, 0)
        self._layout.setSpacing(2)
        self.scroll.setWidget(self.inner)

    def rebuild(
        self,
        segments: Sequence[tuple[str, str]],
        *,
        on_navigate: Callable[[str], None],
    ) -> None:
        """按 (标题, 节点 id) 重建；首段无分隔符，段间以 ``›`` 连接。"""
        while self._layout.count():
            item = self._layout.takeAt(0)
            w = item.widget()
            if w is not None:
                w.deleteLater()

        for i, (title, nid) in enumerate(segments):
            if i > 0:
                sep = QLabel("›", self.inner)
                sep.setObjectName("folderBrowseCrumbSep")
                sep.setAlignment(Qt.AlignmentFlag.AlignCenter)
                sep.setFixedWidth(14)
                sep.setContentsMargins(0, 0, 0, 0)
                self._layout.addWidget(sep, alignment=Qt.AlignmentFlag.AlignVCenter)
            btn = QPushButton(title, self.inner)
            btn.setObjectName("folderBrowseCrumbBtn")
            btn.setFlat(True)
            btn.setCursor(Qt.CursorShape.PointingHandCursor)
            btn.setSizePolicy(QSizePolicy.Policy.Minimum, QSizePolicy.Policy.Fixed)
            btn.clicked.connect(lambda checked=False, x=nid: on_navigate(x))
            self._layout.addWidget(btn, alignment=Qt.AlignmentFlag.AlignVCenter)
        self._layout.addStretch(1)
