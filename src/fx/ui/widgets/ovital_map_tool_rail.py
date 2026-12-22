"""奥维地图页底部工具条。

适应范围、框选和标注动作放在画布下方，不再挡住地图。
"""

from __future__ import annotations

from collections.abc import Callable

from PySide6.QtCore import Qt
from PySide6.QtWidgets import QFrame, QHBoxLayout, QPushButton, QWidget

from fx.ui.tabs.preview_toolbar_styles import TOOLBAR_BUTTON_STYLE

__all__ = ["OvitalMapToolRail"]

#: 按钮最小宽度，避免文字被裁切。
_BUTTON_MIN_WIDTH = 72


class OvitalMapToolRail(QFrame):
    """地图页底部的横排工具条。"""

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setObjectName("ovital_map_tool_rail")
        self.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, True)
        self.setStyleSheet(
            "#ovital_map_tool_rail {"
            "  background: #ffffff;"
            "  border: 1px solid #D0D0D0;"
            "  border-radius: 6px;"
            "}"
        )
        self._layout = QHBoxLayout(self)
        self._layout.setContentsMargins(6, 4, 6, 4)
        self._layout.setSpacing(6)
        self.setMinimumHeight(36)
        self._buttons: dict[str, QPushButton] = {}

    def add_action(
        self,
        key: str,
        text: str,
        slot: Callable[[], None],
        *,
        tooltip: str = "",
        checkable: bool = False,
    ) -> QPushButton:
        """追加一个竖排按钮，并按 ``key`` 登记，便于外部显隐。"""
        button = QPushButton(text, self)
        button.setStyleSheet(TOOLBAR_BUTTON_STYLE)
        button.setCursor(Qt.CursorShape.PointingHandCursor)
        button.setMinimumWidth(_BUTTON_MIN_WIDTH)
        button.setCheckable(checkable)
        if tooltip:
            button.setToolTip(tooltip)
        button.clicked.connect(slot)
        self._layout.addWidget(button)
        self._buttons[key] = button
        return button

    def add_toggle(
        self,
        key: str,
        text: str,
        slot: Callable[[], None],
        *,
        tooltip: str = "",
    ) -> QPushButton:
        """追加可勾选的模式按钮（量距 / 画线 / 落点）。"""
        return self.add_action(key, text, slot, tooltip=tooltip, checkable=True)

    def button(self, key: str) -> QPushButton | None:
        """按登记名取按钮。"""
        return self._buttons.get(key)

    def set_action_visible(self, key: str, visible: bool) -> None:
        """单独控制某个动作是否显示。"""
        button = self._buttons.get(key)
        if button is not None:
            button.setVisible(visible)

    def set_actions_visible(self, keys: tuple[str, ...] | list[str], visible: bool) -> None:
        """批量显隐。"""
        for key in keys:
            self.set_action_visible(key, visible)

    def reposition(self) -> None:
        """底部工具条跟着布局走，不再贴画布角落。"""
        return
