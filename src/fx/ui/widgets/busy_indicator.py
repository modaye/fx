"""简洁的「忙碌」视觉反馈：中央无限旋转弧线（用于预览加载等场景）。"""

from __future__ import annotations

import math

from PySide6.QtCore import QPointF, QRectF, Qt, QTimer
from PySide6.QtGui import QColor, QPainter, QPen
from PySide6.QtWidgets import QHBoxLayout, QLabel, QProgressBar, QVBoxLayout, QWidget


class BusyArcIndicator(QWidget):
    """
    旋转圆弧形忙碌指示器（非确定进度），适合置于面板中央。

    使用定时器驱动 ``paintEvent`` 重绘，无需 GIF 资源。
    """

    def __init__(self, parent: QWidget | None = None, *, size: int = 56, line_width: int = 4) -> None:
        super().__init__(parent)
        self._angle_deg = 0.0
        self._size = max(24, size)
        self._line_width = max(2, line_width)
        self.setFixedSize(self._size, self._size)
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground, True)

        self._timer = QTimer(self)
        self._timer.setInterval(50)
        self._timer.timeout.connect(self._on_tick)

    def showEvent(self, event) -> None:  # noqa: ANN001
        super().showEvent(event)
        self._timer.start()

    def hideEvent(self, event) -> None:  # noqa: ANN001
        self._timer.stop()
        super().hideEvent(event)

    def _on_tick(self) -> None:
        self._angle_deg = (self._angle_deg + 18.0) % 360.0
        self.update()

    def paintEvent(self, event) -> None:  # noqa: ANN001
        del event
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)

        margin = self._line_width
        rect = QRectF(
            float(margin),
            float(margin),
            float(self.width() - 2 * margin),
            float(self.height() - 2 * margin),
        )

        track_pen = QPen(QColor(230, 230, 230))
        track_pen.setWidth(self._line_width)
        track_pen.setCapStyle(Qt.PenCapStyle.RoundCap)
        painter.setPen(track_pen)
        painter.drawArc(rect, 0, 360 * 16)

        accent = QColor(66, 165, 245)
        pen = QPen(accent)
        pen.setWidth(self._line_width)
        pen.setCapStyle(Qt.PenCapStyle.RoundCap)
        painter.setPen(pen)
        span = 270 * 16
        start = int(self._angle_deg * 16)
        painter.drawArc(rect, start, span)

        center = rect.center()
        radius = min(rect.width(), rect.height()) / 2.0
        end_angle = math.radians(self._angle_deg + 270.0 - 90.0)
        dot_r = float(self._line_width) * 0.55
        end_pt = QPointF(
            center.x() + radius * math.cos(end_angle),
            center.y() + radius * math.sin(end_angle),
        )
        painter.setBrush(accent)
        painter.setPen(Qt.PenStyle.NoPen)
        painter.drawEllipse(end_pt, dot_r, dot_r)


class BusyLoadingPanel(QWidget):
    """垂直居中：标题 + 可选旋转弧 + 副标题 + 条形不确定进度条。"""

    def __init__(
        self,
        parent: QWidget | None = None,
        *,
        title: str = "正在加载…",
        subtitle: str | None = None,
        show_bar: bool = True,
        show_arc: bool = False,
    ) -> None:
        super().__init__(parent)
        self.setStyleSheet("background-color: #FFFFFF;")
        layout = QVBoxLayout(self)
        layout.setContentsMargins(32, 32, 32, 32)
        layout.setSpacing(16)
        layout.addStretch(2)

        self._title = QLabel(title, self)
        self._title.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self._title.setStyleSheet("color: #424242; font-size: 16px; font-weight: 600;")
        self._title.setWordWrap(True)
        layout.addWidget(self._title)

        if show_arc:
            row = QHBoxLayout()
            row.addStretch()
            self._arc = BusyArcIndicator(self, size=64, line_width=5)
            row.addWidget(self._arc)
            row.addStretch()
            layout.addLayout(row)
        else:
            self._arc = None

        self._subtitle = QLabel(subtitle or "", self)
        self._subtitle.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self._subtitle.setStyleSheet("color: #9E9E9E; font-size: 12px;")
        self._subtitle.setWordWrap(True)
        layout.addWidget(self._subtitle)

        if show_bar:
            bar = QProgressBar(self)
            bar.setRange(0, 0)
            bar.setTextVisible(False)
            bar.setFixedHeight(5)
            bar.setMaximumWidth(280)
            bar.setStyleSheet(
                "QProgressBar { border: none; background: #EEEEEE; border-radius: 3px; }"
                "QProgressBar::chunk { background: qlineargradient(x1:0,y1:0,x2:1,y2:0,"
                " stop:0 #42A5F5, stop:1 #AB47BC); border-radius: 3px; }",
            )
            bh = QHBoxLayout()
            bh.addStretch()
            bh.addWidget(bar)
            bh.addStretch()
            layout.addLayout(bh)

        layout.addStretch(3)


__all__ = ["BusyArcIndicator", "BusyLoadingPanel"]
