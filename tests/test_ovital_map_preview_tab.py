"""奥维地图预览页签：扩展名匹配、后台加载和关闭时停线程。"""

from __future__ import annotations

import pytest
from PySide6.QtCore import QElapsedTimer, QEventLoop, QObject, Signal

from fx.features.map.infrastructure.ovital import OVITAL_MIME_TYPES, OVITAL_SUFFIX_SET
from fx.core.vfs.service import ROOT_NODE_ID, VirtualFsService
from fx.features.map.presentation.pin_names import set_pin_group_names_visible
from fx.ui.tabs import OvitalMapPreviewTabProvider, build_default_special_tab_registry
from fx.features.map.presentation.preview_tab import OvitalMapPreviewTab
from fx.ui.tabs.tab_registry import TabOpenContext

_KML = """<?xml version="1.0" encoding="UTF-8"?>
<kml xmlns="http://www.opengis.net/kml/2.2">
<Document>
  <name>页签样本</name>
  <Folder>
    <name>标注</name>
    <Placemark>
      <name>N0</name>
      <Point><coordinates>105.9,31.84,0</coordinates></Point>
    </Placemark>
  </Folder>
  <Placemark>
    <name>导线</name>
    <LineString><coordinates>105.9,31.84,0 105.91,31.85,0</coordinates></LineString>
  </Placemark>
</Document>
</kml>
""".encode("utf-8")


class _FakeNode:
    """只提供页签匹配需要的节点字段。"""

    def __init__(self, name: str, *, is_file: bool = True, mime_type: str = "") -> None:
        self.name = name
        self.is_file = is_file
        self.mime_type = mime_type


class _FakeHost:
    """最小宿主：页签只往状态栏发消息。"""

    def __init__(self) -> None:
        class _Signals(QObject):
            status_message = Signal(str, int)

        self.signals = _Signals()
        self.messages: list[str] = []
        self.signals.status_message.connect(lambda text, _timeout: self.messages.append(text))


def _context(vfs: VirtualFsService, name: str, *, is_file: bool = True, mime: str = "") -> TabOpenContext:
    return TabOpenContext(
        node_id="n1",
        node=_FakeNode(name, is_file=is_file, mime_type=mime),  # type: ignore[arg-type]
        vfs=vfs,
        host=_FakeHost(),  # type: ignore[arg-type]
    )


def test_provider_matches_ovital_extensions(vfs: VirtualFsService) -> None:
    provider = OvitalMapPreviewTabProvider()

    assert provider.applies_to(_context(vfs, "工程.ovkml")) is True
    assert provider.applies_to(_context(vfs, "工程.KML")) is True
    assert provider.applies_to(_context(vfs, "对象.ovobj")) is True
    assert provider.applies_to(_context(vfs, "说明.pdf")) is False
    assert provider.applies_to(_context(vfs, "工程.ovkml", mime="application/vnd.google-earth.kml+xml")) is True


def test_provider_rejects_folders(vfs: VirtualFsService) -> None:
    provider = OvitalMapPreviewTabProvider()
    assert provider.applies_to(_context(vfs, "工程.ovkml", is_file=False)) is False


def test_provider_priority_sits_between_spreadsheet_and_word() -> None:
    """低于 Word(90)、高于表格(85)，避免抢走已有类型的打开权。"""
    assert OvitalMapPreviewTabProvider().priority == 87


def test_registry_resolves_ovkml(vfs: VirtualFsService) -> None:
    provider = build_default_special_tab_registry().resolve(_context(vfs, "工程.ovkml"))
    assert isinstance(provider, OvitalMapPreviewTabProvider)


def test_declared_suffixes_cover_both_formats() -> None:
    assert OVITAL_SUFFIX_SET == frozenset({".ovkml", ".kml", ".ovobj"})
    assert "application/vnd.google-earth.kml+xml" in OVITAL_MIME_TYPES


def test_tab_loads_kml_and_lists_features(qapp, vfs: VirtualFsService) -> None:
    folder = vfs.create_folder(ROOT_NODE_ID, "地图")
    node = vfs.create_file(folder.id, "工程.ovkml", _KML)
    host = _FakeHost()
    tab = OvitalMapPreviewTab(node.id, vfs, host)  # type: ignore[arg-type]
    tab.resize(900, 600)
    tab.show()
    try:
        _wait_until_loaded(qapp, tab)
        assert tab.feature_count == 2
        assert tab.document is not None
        assert tab.document.name == "页签样本"
        assert any("已打开地图" in message for message in host.messages)
        assert tab._items_by_id["ovkml-0000"].text(0) == "N0"  # noqa: SLF001
    finally:
        _close_tab(qapp, tab)


def test_canvas_fits_and_picks_a_point(qapp, vfs: VirtualFsService) -> None:
    folder = vfs.create_folder(ROOT_NODE_ID, "点选")
    node = vfs.create_file(folder.id, "工程.ovkml", _KML)
    tab = OvitalMapPreviewTab(node.id, vfs, _FakeHost())  # type: ignore[arg-type]
    tab.resize(900, 600)
    tab.show()
    try:
        _wait_until_loaded(qapp, tab)
        canvas = tab._canvas  # noqa: SLF001
        canvas.fit_view()
        qapp.processEvents()
        feature = tab.document.features[0]  # type: ignore[union-attr]
        lon, lat = feature.parts[0].vertices[0]
        world_x, world_y = canvas.project_lonlat(lon, lat)
        screen = canvas._world_to_screen(world_x, world_y)  # noqa: SLF001
        assert canvas._pick(screen.x(), screen.y()) == feature.id  # noqa: SLF001
    finally:
        _close_tab(qapp, tab)


def test_tree_nodes_have_icons(qapp, vfs: VirtualFsService) -> None:
    """对象树每个节点都要有图标：文件夹和点、线、面各自区分。"""
    folder = vfs.create_folder(ROOT_NODE_ID, "地图")
    node = vfs.create_file(folder.id, "工程.ovkml", _KML)
    host = _FakeHost()
    tab = OvitalMapPreviewTab(node.id, vfs, host)  # type: ignore[arg-type]
    tab.resize(900, 600)
    tab.show()
    try:
        _wait_until_loaded(qapp, tab)
        tree = tab._tree  # noqa: SLF001
        plain: list[str] = []

        def walk(item) -> None:  # noqa: ANN001
            if item.icon(0).isNull():
                plain.append(item.text(0))
            for index in range(item.childCount()):
                walk(item.child(index))

        for index in range(tree.topLevelItemCount()):
            walk(tree.topLevelItem(index))
        assert plain == [], f"这些节点没有图标: {plain}"
    finally:
        _close_tab(qapp, tab)


def test_tree_branch_expander_stylesheet_applied(qapp, vfs: VirtualFsService) -> None:
    """分支展开箭头必须生效，否则看不出文件夹是开还是合。"""
    folder = vfs.create_folder(ROOT_NODE_ID, "地图")
    node = vfs.create_file(folder.id, "工程.ovkml", _KML)
    host = _FakeHost()
    tab = OvitalMapPreviewTab(node.id, vfs, host)  # type: ignore[arg-type]
    tab.resize(900, 600)
    tab.show()
    try:
        _wait_until_loaded(qapp, tab)
        qss = tab._tree.styleSheet()  # noqa: SLF001
        assert "branch" in qss
    finally:
        _close_tab(qapp, tab)


def test_clicking_folder_toggles_expansion(qapp, vfs: VirtualFsService) -> None:
    """单击文件夹应展开或收起；默认只双击有效，用户会以为点坏了。"""
    folder = vfs.create_folder(ROOT_NODE_ID, "地图")
    node = vfs.create_file(folder.id, "工程.ovkml", _KML)
    host = _FakeHost()
    tab = OvitalMapPreviewTab(node.id, vfs, host)  # type: ignore[arg-type]
    tab.resize(900, 600)
    tab.show()
    try:
        _wait_until_loaded(qapp, tab)
        tree = tab._tree  # noqa: SLF001
        item = tree.topLevelItem(0)
        assert item is not None
        item.setExpanded(True)

        tab._on_tree_item_clicked(item, 0)  # noqa: SLF001
        assert item.isExpanded() is False

        tab._on_tree_item_clicked(item, 0)  # noqa: SLF001
        assert item.isExpanded() is True
    finally:
        _close_tab(qapp, tab)


def test_clicking_folder_keeps_canvas_selection(qapp, vfs: VirtualFsService) -> None:
    """选中地物后点到文件夹，画布上的选中不应被清掉。"""
    folder = vfs.create_folder(ROOT_NODE_ID, "地图")
    node = vfs.create_file(folder.id, "工程.ovkml", _KML)
    host = _FakeHost()
    tab = OvitalMapPreviewTab(node.id, vfs, host)  # type: ignore[arg-type]
    tab.resize(900, 600)
    tab.show()
    try:
        _wait_until_loaded(qapp, tab)
        tree = tab._tree  # noqa: SLF001
        feature_item = tab._items_by_id["ovkml-0000"]  # noqa: SLF001
        tree.setCurrentItem(feature_item)
        qapp.processEvents()
        selected = tab._canvas._selected_id  # noqa: SLF001
        assert selected == "ovkml-0000"

        tree.setCurrentItem(tree.topLevelItem(0))
        qapp.processEvents()

        assert tab._canvas._selected_id == selected  # noqa: SLF001
    finally:
        _close_tab(qapp, tab)


def test_name_tree_unchecks_tower_names(qapp, vfs: VirtualFsService) -> None:
    """名称树关掉塔号后，会话记下隐藏键，画布不再画这些名字。"""
    from PySide6.QtCore import Qt

    folder = vfs.create_folder(ROOT_NODE_ID, "地图")
    node = vfs.create_file(folder.id, "工程.ovkml", _KML)
    tab = OvitalMapPreviewTab(node.id, vfs, _FakeHost())  # type: ignore[arg-type]
    tab.resize(900, 600)
    tab.show()
    try:
        _wait_until_loaded(qapp, tab)
        tree = tab._tree  # noqa: SLF001
        tower_item = None

        def walk(item) -> None:  # noqa: ANN001
            nonlocal tower_item
            if item.text(0) == "塔号":
                tower_item = item
            for index in range(item.childCount()):
                walk(item.child(index))

        for index in range(tree.topLevelItemCount()):
            walk(tree.topLevelItem(index))
        assert tower_item is not None
        tower_item.setCheckState(0, Qt.CheckState.Unchecked)
        qapp.processEvents()
        assert "towers" in tab._session.hidden_name_keys  # noqa: SLF001
        feature = tab.document.features[0]  # type: ignore[union-attr]
        assert tab._session.name_visibility().feature_name_visible(feature) is False  # noqa: SLF001
    finally:
        _close_tab(qapp, tab)


def test_name_tree_pin_group_uncheck_does_not_crash(qapp, vfs: VirtualFsService) -> None:
    """关掉设施名称这一组时，树节点可能被重填，不能再去读已经删掉的节点。"""
    from PySide6.QtCore import Qt

    folder = vfs.create_folder(ROOT_NODE_ID, "总平面图")
    node = vfs.create_file(folder.id, "工程.ovkml", _KML)
    tab = OvitalMapPreviewTab(node.id, vfs, _FakeHost())  # type: ignore[arg-type]
    tab.resize(900, 600)
    tab.show()
    try:
        _wait_until_loaded(qapp, tab)
        assert tab.annotations is not None
        pin = tab.annotations.add_pin_at("office", 105.9, 31.84)
        assert pin is not None
        tab._refresh_name_tree_pins()  # noqa: SLF001
        qapp.processEvents()
        tree = tab._tree  # noqa: SLF001
        group = None

        def walk(item) -> None:  # noqa: ANN001
            nonlocal group
            if item.text(0) == "设施名称":
                group = item
            for index in range(item.childCount()):
                walk(item.child(index))

        for index in range(tree.topLevelItemCount()):
            walk(tree.topLevelItem(index))
        assert group is not None
        # 施工图默认关掉设施名，先直接打开整组（不经过树上勾选，避免重建后拿到旧节点）。
        set_pin_group_names_visible(tab.annotations, True)
        tab._refresh_name_tree_pins()  # noqa: SLF001
        qapp.processEvents()
        assert tab.annotations.document.pins[0].show_label is True

        # 重新定位整组节点再取消勾选：上一次重填已经把旧节点删掉了。
        # 组节点的勾选态是「部分选中」，直接 setCheckState 会被 _on_item_changed 忽略，
        # 因此走组信号本身，这正是这条用例要覆盖的路径。
        group = None
        for index in range(tree.topLevelItemCount()):
            walk(tree.topLevelItem(index))
        assert group is not None
        tab._on_pin_group_changed(False)  # noqa: SLF001
        qapp.processEvents()
        assert tab.annotations.document.pins[0].show_label is False
    finally:
        _close_tab(qapp, tab)


def test_map_legend_hides_unchecked_project_line(qapp, vfs: VirtualFsService) -> None:
    """地图页图例关掉线路路径后，画布不再画这类项目线。"""
    folder = vfs.create_folder(ROOT_NODE_ID, "总平面图")
    node = vfs.create_file(folder.id, "工程.ovkml", _KML)
    tab = OvitalMapPreviewTab(node.id, vfs, _FakeHost())  # type: ignore[arg-type]
    tab.resize(900, 600)
    tab.show()
    try:
        _wait_until_loaded(qapp, tab)
        line = next(item for item in tab._canvas._items if item.parts)  # noqa: SLF001
        assert tab._canvas._object_visible(line) is True  # noqa: SLF001
        tab._session.toggle_line("route", False)  # noqa: SLF001
        qapp.processEvents()
        assert tab._canvas._object_visible(line) is False  # noqa: SLF001
        point = next((item for item in tab._canvas._items if item.points and not item.parts), None)  # noqa: SLF001
        if point is not None:
            assert tab._canvas._object_visible(point) is True  # noqa: SLF001
    finally:
        _close_tab(qapp, tab)


def test_feature_icon_differs_by_geometry(qapp) -> None:  # noqa: ARG001
    """点、线、面的图标应不同，否则一眼分不出对象类型。"""
    from fx.features.map.infrastructure.ovital import GeometryKind, MapFeature, MapPart
    from fx.features.map.presentation.widgets.map_name_tree import _feature_icon

    point = MapFeature(id="p", name="塔", folder="", parts=(MapPart(GeometryKind.POINT, ((105.9, 31.8),)),))
    line = MapFeature(
        id="l",
        name="线",
        folder="",
        parts=(MapPart(GeometryKind.LINE, ((105.9, 31.8), (105.91, 31.81))),),
    )
    ring = MapFeature(
        id="r",
        name="面",
        folder="",
        parts=(
            MapPart(
                GeometryKind.RING,
                ((105.9, 31.8), (105.91, 31.8), (105.91, 31.81), (105.9, 31.8)),
            ),
        ),
    )

    keys = {
        name: icon.pixmap(16, 16).toImage().bits().tobytes()
        for name, icon in (
            ("point", _feature_icon(point)),
            ("line", _feature_icon(line)),
            ("ring", _feature_icon(ring)),
        )
    }
    assert keys["point"] != keys["line"]
    assert keys["ring"] != keys["line"]
    assert keys["point"] != keys["ring"]


def _wait_until_loaded(qapp, tab: OvitalMapPreviewTab) -> None:
    """让出主线程，等后台解析的信号回到页签。阻塞睡眠会把这个信号饿死。"""
    timer = QElapsedTimer()
    timer.start()
    started = False
    while timer.elapsed() < 10000:
        qapp.processEvents(QEventLoop.ProcessEventsFlag.AllEvents, 20)
        if tab.document is not None:
            return
        if tab._worker is not None:  # noqa: SLF001
            started = True
        if started and tab._worker is None and tab.document is None:  # noqa: SLF001
            break
    pytest.fail("地图预览没有在时限内加载完成")


def _close_tab(qapp, tab: OvitalMapPreviewTab) -> None:
    from PySide6.QtCore import QCoreApplication, QEvent

    tab.prepare_destroy()
    tab.close()
    QCoreApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete.value)
    qapp.processEvents()
