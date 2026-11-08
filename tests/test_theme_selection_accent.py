"""``fx.ui.theme`` 的样式装配测试：Win11 选中竖条抑制与主题加载。

测试只断言「判定逻辑」与「选项改写」，不触发真实绘制：
在 pytest + Windows 下走原生风格绘制路径会触发 Qt 的访问冲突。
"""

from __future__ import annotations

from collections.abc import Iterator

import pytest
from PySide6.QtGui import QColor, QPalette
from PySide6.QtWidgets import (
    QApplication,
    QListView,
    QProxyStyle,
    QStyle,
    QStyleOptionViewItem,
    QTreeView,
)

from fx.ui import theme


@pytest.fixture
def app(qapp: QApplication) -> Iterator[QApplication]:
    """复用 pytest-qt 的 QApplication，并在用例结束后复位样式。"""
    current = qapp.style()
    original_base = current.baseStyle() if isinstance(current, QProxyStyle) else None
    original_style_name = current.objectName()
    original_qss = qapp.styleSheet()

    yield qapp

    qapp.setStyleSheet("")
    qapp.setStyle(original_base if original_base is not None else original_style_name)
    qapp.setStyleSheet(original_qss)


def test_suppress_selection_accent_wraps_current_style(app: QApplication) -> None:
    """包装后应把原生风格保留为 base。"""
    base_name = app.style().objectName()

    theme.suppress_selection_accent(app)

    assert isinstance(app.style(), theme.SelectionAccentSuppressor)
    assert app.style().baseStyle().objectName() == base_name


def test_suppress_selection_accent_is_idempotent(app: QApplication) -> None:
    """重复调用不应层层包裹代理风格。"""
    base_name = app.style().objectName()

    theme.suppress_selection_accent(app)
    theme.suppress_selection_accent(app)

    assert isinstance(app.style(), theme.SelectionAccentSuppressor)
    assert app.style().baseStyle().objectName() == base_name


def test_transparent_accent_copy_keeps_original_option_intact() -> None:
    """抑制只作用于副本：返回的选项 Accent 透明，调用方选项保持不变。"""
    style = theme.SelectionAccentSuppressor()
    option = QStyleOptionViewItem()
    option.state = QStyle.StateFlag.State_Selected
    option.palette.setColor(QPalette.ColorRole.Accent, QColor("#3F484D"))

    suppressed = style._with_transparent_accent(option)

    assert suppressed.palette.color(QPalette.ColorRole.Accent).alpha() == 0
    assert option.palette.color(QPalette.ColorRole.Accent) == QColor("#3F484D")


@pytest.mark.parametrize(
    ("selected", "expected"),
    [(True, True), (False, False)],
)
def test_row_panel_suppression_requires_selection(selected: bool, expected: bool) -> None:
    """``PE_PanelItemViewRow`` 只在选中时抑制（树 / 表的整行面板）。"""
    option = QStyleOptionViewItem()
    option.state = (
        QStyle.StateFlag.State_Selected if selected else QStyle.StateFlag.State_Enabled
    )

    actual = theme.SelectionAccentSuppressor._row_panel_needs_suppression(
        QStyle.PrimitiveElement.PE_PanelItemViewRow, option
    )

    assert actual is expected


def test_row_panel_suppression_ignores_other_primitives() -> None:
    """其他绘制原语不受影响。"""
    option = QStyleOptionViewItem()
    option.state = QStyle.StateFlag.State_Selected

    assert not theme.SelectionAccentSuppressor._row_panel_needs_suppression(
        QStyle.PrimitiveElement.PE_Frame, option
    )


@pytest.mark.parametrize(
    ("widget_factory", "selected", "expected"),
    [
        (QListView, True, True),
        (QListView, False, False),
        (QTreeView, True, False),  # 树/表走 PE_PanelItemViewRow，不走这里
    ],
)
def test_item_view_suppression_only_for_selected_list_items(
    widget_factory, selected: bool, expected: bool
) -> None:
    """``CE_ItemViewItem`` 仅在 ``QListView`` 且选中时抑制。"""
    option = QStyleOptionViewItem()
    option.state = (
        QStyle.StateFlag.State_Selected if selected else QStyle.StateFlag.State_Enabled
    )

    actual = theme.SelectionAccentSuppressor._item_view_needs_suppression(
        QStyle.ControlElement.CE_ItemViewItem, option, widget_factory()
    )

    assert actual is expected


def test_suppression_helpers_tolerate_none_option() -> None:
    """缺少选项时不应崩溃，也不应改写绘制。"""
    style = theme.SelectionAccentSuppressor
    assert not style._row_panel_needs_suppression(
        QStyle.PrimitiveElement.PE_PanelItemViewRow, None
    )
    assert not style._item_view_needs_suppression(
        QStyle.ControlElement.CE_ItemViewItem, None, QListView()
    )


def test_apply_light_stylesheet_loads_packaged_qss(app: QApplication) -> None:
    """``apply_light_stylesheet`` 应把包内 QSS 内容装到应用上。"""
    theme.apply_light_stylesheet(app)

    qss = app.styleSheet()
    assert qss
    assert "QTreeView::item:selected" in qss
