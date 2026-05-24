"""欢迎页：快捷入口卡片，经 :class:`~fx.ui.signals.AppSignals` 与主窗口解耦。"""

from __future__ import annotations

from PySide6.QtCore import Qt, Signal
from PySide6.QtWidgets import (
    QFrame,
    QHBoxLayout,
    QLabel,
    QVBoxLayout,
    QWidget,
)

from fx.ui.signals import AppSignals
from fx.ui.user_preferences import read_system_title


class _ActionCard(QFrame):
    """可点击卡片。"""

    clicked = Signal()

    def __init__(self, emoji: str, title: str, desc: str, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setObjectName("welcomeActionCard")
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
        self.setFixedSize(200, 140)

    def mousePressEvent(self, event) -> None:  # type: ignore[override]
        self.clicked.emit()
        super().mousePressEvent(event)


class WelcomeTab(QWidget):
    """首屏欢迎：导入、刷新、后续可接任务中心等入口。"""

    def __init__(self, signals: AppSignals, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._signals = signals
        outer = QVBoxLayout(self)
        outer.setAlignment(Qt.AlignmentFlag.AlignCenter)

        self._title_label = QLabel(read_system_title(), self)
        self._title_label.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self._title_label.setStyleSheet(
            "font-size: 24px; font-weight: bold; color: #0d6efd; margin-bottom: 4px;"
        )
        outer.addWidget(self._title_label)

        subtitle = QLabel("工作空间 · 虚拟树 · 预览与导入", self)
        subtitle.setAlignment(Qt.AlignmentFlag.AlignCenter)
        subtitle.setStyleSheet("font-size: 14px; color: #6c757d; margin-bottom: 24px;")
        outer.addWidget(subtitle)

        grid = QHBoxLayout()
        grid.setSpacing(16)
        grid.setAlignment(Qt.AlignmentFlag.AlignCenter)

        c1 = _ActionCard("📄", "导入文件", "将本地文件复制到当前目录（树选中文件夹或根）", self)
        c1.clicked.connect(self._signals.import_files_requested.emit)
        grid.addWidget(c1)

        c2 = _ActionCard("📁", "导入文件夹", "递归复制本地目录结构", self)
        c2.clicked.connect(self._signals.import_folder_requested.emit)
        grid.addWidget(c2)

        c3 = _ActionCard("🔄", "刷新树", "重建左侧目录树缓存（F5）", self)
        c3.clicked.connect(self._signals.refresh_tree_requested.emit)
        grid.addWidget(c3)

        outer.addLayout(grid)
        outer.addStretch()

        self.setStyleSheet(
            """
            QFrame#welcomeActionCard {
                background: #ffffff;
                border: 1px solid #dee2e6;
                border-radius: 8px;
                padding: 16px;
            }
            QFrame#welcomeActionCard:hover {
                border-color: #6ea8fe;
                background: #f8f9ff;
            }
            """
        )

    def set_system_title(self, title: str) -> None:
        """主窗口在「系统名称配置」保存后刷新欢迎页标题。"""
        self._title_label.setText((title or "").strip() or read_system_title())


__all__ = ["WelcomeTab"]
