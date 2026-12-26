"""导航面板：可配置快捷入口卡片，经 :class:`~fx.ui.signals.AppSignals` 与主窗口解耦。"""

from __future__ import annotations

from PySide6.QtCore import Qt, Signal
from PySide6.QtWidgets import (
    QFrame,
    QHBoxLayout,
    QLabel,
    QScrollArea,
    QSizePolicy,
    QVBoxLayout,
    QWidget,
)

from fx.ui.navigation_panel_prefs import (
    NAVIGATION_ACTION_SPECS,
    NAVIGATION_PANEL_COLUMNS_PER_ROW,
    read_navigation_panel_action_ids,
)
from fx.ui.signals import AppSignals
from fx.ui.user_preferences import read_navigation_subtitle, read_system_title


class _ActionCard(QFrame):
    """可点击卡片。"""

    clicked = Signal()

    def __init__(self, emoji: str, title: str, desc: str, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setObjectName("navigationActionCard")
        layout = QVBoxLayout(self)
        layout.setSpacing(6)
        icon_label = QLabel(emoji, self)
        icon_label.setStyleSheet("font-size: 28px; background: transparent;")
        layout.addWidget(icon_label)
        title_label = QLabel(title, self)
        title_label.setStyleSheet(
            "font-size: 14px; font-weight: bold; color: #343a40; background: transparent;"
        )
        layout.addWidget(title_label)
        desc_label = QLabel(desc, self)
        desc_label.setWordWrap(True)
        desc_label.setStyleSheet("font-size: 12px; color: #6c757d; background: transparent;")
        layout.addWidget(desc_label)
        layout.addStretch()
        # 宽度保持卡片网格；高度跟内容走，避免固定高度把整页最小高度撑满。
        self.setFixedWidth(200)
        self.setSizePolicy(QSizePolicy.Policy.Fixed, QSizePolicy.Policy.Minimum)

    def mousePressEvent(self, event) -> None:  # type: ignore[override]
        self.clicked.emit()
        super().mousePressEvent(event)


class NavigationPanelTab(QWidget):
    """首屏导航：按设置显示导入、刷新、数据源、工作空间、Word 校验等快捷入口。"""

    def __init__(self, signals: AppSignals, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._signals = signals
        shell = QVBoxLayout(self)
        shell.setContentsMargins(0, 0, 0, 0)
        shell.setSpacing(0)

        # 内容超出可视高度时由滚动区承接，页本身的最小高度不再等于整页卡片高度。
        self._scroll = QScrollArea(self)
        self._scroll.setObjectName("navigationPanelScroll")
        self._scroll.setWidgetResizable(True)
        self._scroll.setFrameShape(QFrame.Shape.NoFrame)
        self._scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self._scroll.setVerticalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAsNeeded)
        shell.addWidget(self._scroll)

        body = QWidget()
        outer = QVBoxLayout(body)
        outer.setContentsMargins(24, 24, 24, 24)

        self._title_label = QLabel(read_system_title(), body)
        self._title_label.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self._title_label.setStyleSheet(
            "font-size: 24px; font-weight: bold; color: #0d6efd; margin-bottom: 4px;"
        )
        outer.addWidget(self._title_label, alignment=Qt.AlignmentFlag.AlignHCenter)

        self._subtitle_label = QLabel(read_navigation_subtitle(), body)
        self._subtitle_label.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self._subtitle_label.setStyleSheet("font-size: 14px; color: #6c757d; margin-bottom: 24px;")
        outer.addWidget(self._subtitle_label, alignment=Qt.AlignmentFlag.AlignHCenter)

        # 标题固定在上方；快捷卡片在剩余区域垂直居中
        outer.addStretch(1)

        self._cards_host = QWidget(body)
        self._cards_layout = QVBoxLayout(self._cards_host)
        self._cards_layout.setSpacing(16)
        self._cards_layout.setAlignment(Qt.AlignmentFlag.AlignCenter)
        outer.addWidget(self._cards_host, alignment=Qt.AlignmentFlag.AlignHCenter)

        outer.addStretch(1)
        self._scroll.setWidget(body)

        self.setStyleSheet(
            """
            QFrame#navigationActionCard {
                background: #ffffff;
                border: 1px solid #dee2e6;
                border-radius: 8px;
                padding: 16px;
            }
            QFrame#navigationActionCard:hover {
                border-color: #6ea8fe;
                background: #f8f9ff;
            }
            """
        )
        self.rebuild_actions()

    def rebuild_actions(self) -> None:
        """按「导航面板设置」重建快捷卡片（每行最多 4 个，超出换行）。"""
        while self._cards_layout.count():
            item = self._cards_layout.takeAt(0)
            row_w = item.widget()
            if row_w is not None:
                row_w.deleteLater()

        action_ids = [
            aid
            for aid in read_navigation_panel_action_ids()
            if aid in NAVIGATION_ACTION_SPECS
        ]
        cols = NAVIGATION_PANEL_COLUMNS_PER_ROW
        for row_start in range(0, len(action_ids), cols):
            row_widget = QWidget(self._cards_host)
            row_layout = QHBoxLayout(row_widget)
            row_layout.setContentsMargins(0, 0, 0, 0)
            row_layout.setSpacing(16)
            row_layout.setAlignment(Qt.AlignmentFlag.AlignCenter)
            for aid in action_ids[row_start : row_start + cols]:
                spec = NAVIGATION_ACTION_SPECS[aid]
                card = _ActionCard(spec.emoji, spec.title, spec.description, row_widget)
                sig = getattr(self._signals, spec.signal_name, None)
                if sig is not None:
                    card.clicked.connect(sig.emit)
                row_layout.addWidget(card)
            self._cards_layout.addWidget(row_widget)
        self._keep_content_minimum_width()

    def _keep_content_minimum_width(self) -> None:
        """滚动只放开高度。卡片网格需要的宽度仍留给整页，本轮不改最小宽度。"""
        margins = 48
        cards_width = self._cards_host.minimumSizeHint().width() + margins
        title_width = max(
            self._title_label.minimumSizeHint().width(),
            self._subtitle_label.minimumSizeHint().width(),
        ) + margins
        self.setMinimumWidth(max(cards_width, title_width, 1))

    def set_system_title(self, title: str) -> None:
        """主窗口在「系统名称配置」保存后刷新导航面板主标题。"""
        self._title_label.setText((title or "").strip() or read_system_title())
        self._keep_content_minimum_width()

    def set_navigation_subtitle(self, subtitle: str) -> None:
        """主窗口在「系统名称配置」保存后刷新导航面板副标题。"""
        self._subtitle_label.setText((subtitle or "").strip() or read_navigation_subtitle())
        self._keep_content_minimum_width()


# 兼容旧名称
WelcomeTab = NavigationPanelTab

__all__ = ["NavigationPanelTab", "WelcomeTab"]
