"""图层表：同一行管画出和写名，名称树不再重复周边线路和地名。"""

from __future__ import annotations

from PySide6.QtCore import Qt

from fx.features.map.infrastructure.map_annotations.symbols import default_symbol_library
from fx.features.map.infrastructure.map_export.name_visibility import line_name_key, place_name_key
from fx.features.map.presentation.sheet_session import MapSheetSession
from fx.features.map.presentation.widgets.legend_panel import LegendPanel
from fx.features.map.presentation.widgets.map_name_tree import MapNameTree

_ROLE_STYLE_KEY = Qt.ItemDataRole.UserRole + 3
_ROLE_PLACE_KEY = Qt.ItemDataRole.UserRole + 4
_ROLE_CELL_ROLE = Qt.ItemDataRole.UserRole + 2


def _panel(qapp) -> tuple[LegendPanel, MapSheetSession]:  # noqa: ARG001
    session = MapSheetSession("layer-panel", load_prefs=False)
    panel = LegendPanel()
    panel.bind(session, default_symbol_library())
    return panel, session


def _row(panel: LegendPanel, *, style_key: str = "", place_key: str = "", role: str = ""):
    for index in range(panel._list.count()):
        item = panel._list.item(index)
        if item is None:
            continue
        if style_key and item.data(0, _ROLE_STYLE_KEY) == style_key:
            return item
        if place_key and item.data(0, _ROLE_PLACE_KEY) == place_key:
            return item
        if role and item.data(0, _ROLE_CELL_ROLE) == role and not style_key and not place_key:
            return item
    return None


def _tree_labels(tree: MapNameTree) -> list[str]:
    labels: list[str] = []

    def walk(item) -> None:  # noqa: ANN001
        labels.append(item.text(0))
        for index in range(item.childCount()):
            walk(item.child(index))

    widget = tree.tree
    for index in range(widget.topLevelItemCount()):
        walk(widget.topLevelItem(index))
    return labels


def test_layer_row_has_draw_and_name(qapp) -> None:
    """国道这一行同时有画出和写名。"""
    panel, _session = _panel(qapp)
    headers = [panel._list.headerItem().text(column) for column in range(3)]
    assert headers == ["图层", "画出", "写名"]
    row = _row(panel, style_key="national")
    assert row is not None
    assert panel.draw_box(row) is not None
    assert panel.name_box(row) is not None


def test_hiding_draw_disables_name_without_dropping_line(qapp) -> None:
    """关掉画出后，写名灰掉；线路不再画出，名称偏好仍保留。"""
    panel, session = _panel(qapp)
    row = _row(panel, style_key="national")
    assert row is not None
    draw = panel.draw_box(row)
    name = panel.name_box(row)
    assert draw is not None and name is not None
    assert name.isChecked() is True
    draw.setChecked(False)
    qapp.processEvents()
    assert "national" not in session.visible_line_keys
    row = _row(panel, style_key="national")
    assert row is not None
    name = panel.name_box(row)
    assert name is not None
    assert name.isEnabled() is False
    assert session.name_visibility().line_name_visible("national") is True


def test_unchecking_name_keeps_the_line_drawn(qapp) -> None:
    """只关写名时，线还在，名字进隐藏键。"""
    panel, session = _panel(qapp)
    row = _row(panel, style_key="river")
    assert row is not None
    name = panel.name_box(row)
    assert name is not None
    name.setChecked(False)
    qapp.processEvents()
    assert "river" in session.visible_line_keys
    assert line_name_key("river") in session.hidden_name_keys
    assert session.name_visibility().line_name_visible("river") is False


def test_place_row_controls_symbol_and_name(qapp) -> None:
    """地名级别同一行管符号和名字。"""
    panel, session = _panel(qapp)
    row = _row(panel, place_key="town")
    assert row is not None
    draw = panel.draw_box(row)
    name = panel.name_box(row)
    assert draw is not None and name is not None
    name.setChecked(False)
    qapp.processEvents()
    assert "town" in session.visible_place_keys
    assert place_name_key("town") in session.hidden_name_keys
    draw = panel.draw_box(_row(panel, place_key="town"))
    assert draw is not None
    draw.setChecked(False)
    qapp.processEvents()
    assert "town" not in session.visible_place_keys
    name = panel.name_box(_row(panel, place_key="town"))
    assert name is not None
    assert name.isEnabled() is False


def test_toggle_keeps_layer_list_scroll(qapp) -> None:
    """勾选画出或写名后，图层表停在原来的位置，不跳回顶部。"""
    panel, session = _panel(qapp)
    panel.resize(280, 180)
    panel.show()
    qapp.processEvents()
    bar = panel._list.verticalScrollBar()
    bar.setValue(bar.maximum())
    before = bar.value()
    session.toggle_line("river", False)
    qapp.processEvents()
    assert bar.value() == before
    row = _row(panel, style_key="river")
    assert row is not None
    draw = panel.draw_box(row)
    assert draw is not None
    assert draw.isChecked() is False


def test_name_tree_keeps_project_and_pins_only(qapp) -> None:
    """名称树不再列出周边线路名、地名和项目线路名。"""
    session = MapSheetSession("layer-tree", load_prefs=False)
    tree = MapNameTree()
    tree.bind(session)
    labels = _tree_labels(tree)
    assert "项目对象" in labels
    assert "塔号" in labels
    assert "设施名称" in labels
    assert "周边线路名" not in labels
    assert "项目线路名" not in labels
    assert "地名" not in labels
    assert "国道" not in labels
    assert "市、县名称" not in labels
