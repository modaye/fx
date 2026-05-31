"""配置应用/项目显示名称（主窗口标题、导航面板、关于等）。"""

from __future__ import annotations

from PySide6.QtWidgets import (
    QDialog,
    QDialogButtonBox,
    QFormLayout,
    QLabel,
    QLineEdit,
    QVBoxLayout,
    QWidget,
)

from fx.ui.user_preferences import (
    DEFAULT_NAVIGATION_SUBTITLE,
    DEFAULT_SYSTEM_TITLE,
    read_navigation_subtitle,
    read_system_title,
    write_navigation_subtitle,
    write_system_title,
)


class SystemNameSettingsDialog(QDialog):
    """系统名称配置：持久化到 QSettings，保存后由主窗口刷新标题与导航面板。"""

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setWindowTitle("系统名称配置")
        self.setMinimumWidth(440)
        layout = QVBoxLayout(self)
        hint = QLabel(
            "设置本项目的显示名称与导航面板副标题，将用于主窗口标题、导航面板与「关于」对话框。"
            "任一项留空并确定将恢复为默认文案。"
        )
        hint.setWordWrap(True)
        layout.addWidget(hint)
        form = QFormLayout()
        self._name = QLineEdit()
        self._name.setPlaceholderText(DEFAULT_SYSTEM_TITLE)
        self._name.setText(read_system_title())
        self._name.setClearButtonEnabled(True)
        form.addRow("系统名称", self._name)
        self._subtitle = QLineEdit()
        self._subtitle.setPlaceholderText(DEFAULT_NAVIGATION_SUBTITLE)
        self._subtitle.setText(read_navigation_subtitle())
        self._subtitle.setClearButtonEnabled(True)
        form.addRow("导航副标题", self._subtitle)
        layout.addLayout(form)
        buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel)
        buttons.accepted.connect(self._accept)
        buttons.rejected.connect(self.reject)
        layout.addWidget(buttons)

    def _accept(self) -> None:
        write_system_title(self._name.text())
        write_navigation_subtitle(self._subtitle.text())
        self.accept()


__all__ = ["SystemNameSettingsDialog"]
