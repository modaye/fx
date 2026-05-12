"""带 Ctrl+滚轮缩放的 ``QPdfView``（预览 Tab 复用）。"""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

from PySide6.QtCore import Qt
from PySide6.QtGui import QWheelEvent
from PySide6.QtPdfWidgets import QPdfView
from PySide6.QtWidgets import QWidget


class InteractivePdfView(QPdfView):
    """
    按住 Ctrl 并滚动鼠标滚轮时按步进调整缩放因子。

    ``zoom_step_callback`` 接收带符号的百分比步进（如 ``+10`` / ``-10``），
    由宿主 Tab 更新 ``zoomFactor`` 或切换 ``ZoomMode``。
    """

    def __init__(
        self,
        zoom_step_callback: Callable[[int], Any],
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self._zoom_step_callback = zoom_step_callback
        # 白色背景色
        self.setStyleSheet("background-color: #FFFFFF;")

    def wheelEvent(self, event: QWheelEvent) -> None:
        if event.modifiers() & Qt.KeyboardModifier.ControlModifier:
            delta = event.angleDelta().y()
            if delta > 0:
                self._zoom_step_callback(10)
            elif delta < 0:
                self._zoom_step_callback(-10)
            event.accept()
            return
        super().wheelEvent(event)


__all__ = ["InteractivePdfView"]
