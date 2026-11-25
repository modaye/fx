"""导航面板快捷入口显示配置。"""

from __future__ import annotations

from PySide6.QtWidgets import (
    QCheckBox,
    QDialog,
    QDialogButtonBox,
    QLabel,
    QMessageBox,
    QVBoxLayout,
    QWidget,
)

from fx.ui.navigation_panel_prefs import (
    ALL_NAVIGATION_ACTION_IDS,
    NAVIGATION_ACTION_SPECS,
    NAVIGATION_PANEL_COLUMNS_PER_ROW,
    read_navigation_panel_action_ids,
    write_navigation_panel_action_ids,
)


class NavigationPanelSettingsDialog(QDialog):
    """勾选导航面板要显示的快捷功能。"""

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setWindowTitle("导航面板设置")
        self.setMinimumWidth(460)
        layout = QVBoxLayout(self)
        hint = QLabel(
            f"勾选要在「导航面板」页显示的快捷入口。至少保留一项。"
            f"显示顺序按下方列表自上而下排列；"
            f"页面上每行最多 {NAVIGATION_PANEL_COLUMNS_PER_ROW} 个，超出自动换行。"
        )
        hint.setWordWrap(True)
        layout.addWidget(hint)

        visible = set(read_navigation_panel_action_ids())
        self._checks: dict[str, QCheckBox] = {}
        for aid in ALL_NAVIGATION_ACTION_IDS:
            spec = NAVIGATION_ACTION_SPECS[aid]
            cb = QCheckBox(spec.settings_label)
            cb.setChecked(aid in visible)
            cb.setToolTip(spec.description)
            self._checks[aid] = cb
            layout.addWidget(cb)

        buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel)
        buttons.accepted.connect(self._accept)
        buttons.rejected.connect(self.reject)
        layout.addWidget(buttons)

    def _accept(self) -> None:
        selected = [aid for aid in ALL_NAVIGATION_ACTION_IDS if self._checks[aid].isChecked()]
        if not selected:
            QMessageBox.warning(self, "导航面板设置", "请至少勾选一项快捷功能。")
            return
        write_navigation_panel_action_ids(selected)
        self.accept()


__all__ = ["NavigationPanelSettingsDialog"]
