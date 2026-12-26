"""上下分栏后，内容页不能再用过大的最小高度把分割条钉死。"""

from __future__ import annotations

from datetime import datetime, timezone
from types import SimpleNamespace

from PySide6.QtCore import Qt
from PySide6.QtWidgets import QApplication, QScrollArea, QWidget

from fx.domain.dtos import NodeDTO
from fx.domain.types import NodeKind
from fx.features.crossing_net.application.dtos import CrossingSceneContext
from fx.features.crossing_net.domain.crossing_net import CrossingNetPrefs, CrossingSceneMatch
from fx.features.crossing_net.presentation.panel import CrossingNetPanel
from fx.features.map.presentation.dialogs.export_preview_dialog import MapExportPreviewPane
from fx.features.map.presentation.widgets.sheet_preview_canvas import ExportPreviewCanvas
from fx.ui.document_tab_groups import DocumentTabGroups
from fx.ui.signals import AppSignals
from fx.ui.welcome_tab import NavigationPanelTab, _ActionCard


def _node(node_id: str, name: str) -> NodeDTO:
    now = datetime.now(timezone.utc)
    return NodeDTO(
        id=node_id,
        parent_id="p",
        name=name,
        kind=NodeKind.FILE,
        order_index=0,
        storage_key=None,
        mime_type=None,
        size_bytes=None,
        extra={},
        created_at=now,
        updated_at=now,
    )


def _crossing_panel() -> CrossingNetPanel:
    context = CrossingSceneContext(
        match=CrossingSceneMatch(matched=True, span_name="N1", role="source"),
        prefs=CrossingNetPrefs(),
        dwg_node=_node("n", "a.dwg"),
        data_workbook=None,
    )
    panel = CrossingNetPanel(
        SimpleNamespace(),
        context,
        get_canvas=lambda: None,
        get_document=lambda: None,
    )
    panel.setFixedWidth(448)
    return panel


def test_navigation_page_scrolls_instead_of_locking_min_height(qapp: QApplication) -> None:
    """导航页应能垂直滚动，最小高度不能再被整页卡片撑到默认窗口一半以上。"""
    panel = NavigationPanelTab(AppSignals())
    panel.ensurePolished()
    scroll = panel.findChild(QScrollArea)
    assert scroll is not None
    assert scroll.verticalScrollBarPolicy() != Qt.ScrollBarPolicy.ScrollBarAlwaysOff
    assert panel.minimumSizeHint().height() < 200
    cards = panel.findChildren(_ActionCard)
    assert cards
    assert all(card.minimumHeight() < 140 or card.maximumHeight() > 140 for card in cards)
    # 本轮只放开高度，导航页最小宽度仍按卡片网格保留。
    assert panel.minimumWidth() >= 800


def test_crossing_panel_scrolls_instead_of_locking_min_height(qapp: QApplication) -> None:
    """跨越封网右侧按钮区应能垂直滚动，最小高度不能再接近整列按钮总高。"""
    panel = _crossing_panel()
    panel.ensurePolished()
    scroll = panel.findChild(QScrollArea)
    assert scroll is not None
    assert scroll.verticalScrollBarPolicy() != Qt.ScrollBarPolicy.ScrollBarAlwaysOff
    assert panel.minimumSizeHint().height() < 200
    buttons = list(panel._point_buttons.values())  # noqa: SLF001
    assert buttons
    # 拾取后按钮要显示两行坐标，46px 仍留给按钮本身；整页高度交给滚动区。
    assert all(button.minimumHeight() >= 46 for button in buttons)


def test_map_export_pane_min_height_is_not_stacked_from_fixed_mins(qapp: QApplication) -> None:
    """出图页不能再把画布 320 和名称树 180 叠成整页最小高度。"""
    canvas = ExportPreviewCanvas()
    pane = MapExportPreviewPane()
    pane.ensurePolished()
    assert canvas.minimumHeight() < 320
    assert pane._name_tree.minimumHeight() < 180  # noqa: SLF001
    assert pane.minimumSizeHint().height() < 280
    assert pane.minimumHeight() < 280


def test_vertical_split_can_shrink_navigation_pane(qapp: QApplication) -> None:
    """导航页在主栏时，上下分栏应能把主栏拖矮，给另一侧留出空间。"""
    groups = DocumentTabGroups()
    nav = NavigationPanelTab(AppSignals())
    groups.primary.addTab(nav, "导航")
    other = QWidget()
    other.setMinimumHeight(40)
    secondary = groups.split(Qt.Orientation.Vertical)
    secondary.addTab(other, "内容")
    groups.resize(900, 700)
    groups.show()
    qapp.processEvents()

    groups.splitter.setSizes([180, 520])
    qapp.processEvents()
    sizes = groups.splitter.sizes()
    assert sizes[0] < 300
    assert sizes[1] > 300
    assert groups.splitter.childrenCollapsible() is False
