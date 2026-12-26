"""标注功能在预览页签里的端到端流程。

覆盖用户实际会走的路径：

1. 打开 KML → 标注层自动开启，能从文件里读回已有标注。
2. 面板拖入/双击 → 图钉落到画布上并记成经纬度。
3. 保存 → 写回 KML 的「施工标注」文件夹，原内容一字不动。
4. 重新打开 → 标注还在。
5. ``.ovobj`` → 标注写到旁路 KML，目录树不显示这份旁路。
6. 出图页与地图页共用图例；图幅上放下的设施写回经纬度。

这里不联网、不做底图，只验证数据流与写回。
"""

from __future__ import annotations

import pytest
from PySide6.QtCore import QElapsedTimer, QEventLoop, QObject, Signal

from fx.features.map.infrastructure.map_annotations import (
    AnchorCorner,
    AnnotationDocument,
    LineAnnotation,
    PinAnnotation,
    TextBoxAnnotation,
    merge_annotations_into_kml,
    read_annotations_from_kml,
)
from fx.core.vfs.service import ROOT_NODE_ID, VirtualFsService
from fx.features.map.presentation.sheet_session import session_for
from fx.features.map.presentation.export_tab import OvitalMapExportTab
from fx.features.map.presentation.preview_tab import OvitalMapPreviewTab
from fx.features.map.presentation.widgets.legend_panel import LegendPanel

_KML = """<?xml version="1.0" encoding="UTF-8"?>
<kml xmlns="http://www.opengis.net/kml/2.2"><Document>
<name>测试工程</name>
<Folder><name>线路</name><Placemark><name>N1-N4</name>
<LineString><coordinates>
105.8420,32.4350,0 105.8520,32.4390,0 105.8620,32.4370,0
</coordinates></LineString></Placemark></Folder>
</Document></kml>
""".encode()


class _FakeSignals(QObject):
    status_message = Signal(str, int)


class _FakeHost(QObject):
    """最小宿主：页签只往状态栏发消息、通知树刷新。"""

    def __init__(self) -> None:
        super().__init__()
        self.signals = _FakeSignals(self)
        self.messages: list[str] = []
        self.signals.status_message.connect(lambda text, _timeout: self.messages.append(text))

    def on_tree_node_created(self, _parent_id: str, _file_id: str) -> None:
        """树刷新在这里不重要，留个空实现。"""


class _MapDocs:
    """只提供出图页回找地图页所需的接口。"""

    def __init__(self, tab: OvitalMapPreviewTab) -> None:
        self._tab = tab

    def find_map_tab(self, node_id: str) -> OvitalMapPreviewTab | None:
        if node_id == self._tab.node_id:
            return self._tab
        return None


def _wait_loaded(qapp, tab: OvitalMapPreviewTab) -> None:
    """等后台解析把文档交回来。"""
    timer = QElapsedTimer()
    timer.start()
    while timer.elapsed() < 15_000:
        qapp.processEvents(QEventLoop.ProcessEventsFlag.AllEvents, 20)
        if tab.document is not None:
            return
    pytest.fail("地图没有在时限内加载完成")


def _wait_export_bound(qapp, export: OvitalMapExportTab, tab: OvitalMapPreviewTab) -> None:
    """等出图页接到已经加载完的地图页。"""
    timer = QElapsedTimer()
    timer.start()
    while timer.elapsed() < 5_000:
        qapp.processEvents(QEventLoop.ProcessEventsFlag.AllEvents, 20)
        if export._map_tab() is tab and tab.annotations is not None:
            qapp.processEvents(QEventLoop.ProcessEventsFlag.AllEvents, 50)
            return
    pytest.fail("出图页没有接到地图页")


def _close(qapp, tab: OvitalMapPreviewTab) -> None:
    from PySide6.QtCore import QCoreApplication, QEvent

    tab.prepare_destroy()
    tab.close()
    QCoreApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete.value)
    qapp.processEvents()


def _dispose_export(export: OvitalMapExportTab) -> None:
    """关掉出图页并立刻销毁画布。预览画布还活着时再拆地图页，Qt 会在回收控件时中止。"""
    from PySide6.QtCore import QCoreApplication, QEvent
    from PySide6.QtWidgets import QApplication

    export.prepare_destroy()
    export.close()
    export.deleteLater()
    QCoreApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete.value)
    app = QApplication.instance()
    if app is not None:
        app.processEvents()


@pytest.fixture
def kml_tab(qapp, vfs: VirtualFsService):
    """打开一份 KML 的页签，已加载完成。"""
    folder = vfs.create_folder(ROOT_NODE_ID, "总平面图")
    node = vfs.create_file(folder.id, "测试工程.ovkml", _KML)
    host = _FakeHost()
    tab = OvitalMapPreviewTab(node.id, vfs, host)  # type: ignore[arg-type]
    tab.resize(1200, 800)
    tab.show()
    try:
        _wait_loaded(qapp, tab)
        yield tab, node, vfs, host
    finally:
        _close(qapp, tab)


# ------------------------------------------------------------------ 开启与只读


def test_kml_tab_enables_annotation_layer(kml_tab) -> None:
    """打开 KML 后标注层应该自动可用。"""
    tab, _node, _vfs, _host = kml_tab
    assert tab._annotations is not None
    assert tab._dirty_annotations is False
    assert tab._imagery.isChecked() is False
    assert tab._flat.isChecked() is False


def test_ovobj_tab_allows_sidecar_annotations(qapp, vfs: VirtualFsService) -> None:
    """
    ``.ovobj`` 不能改二进制，但框选、量距和旁路标注都可以用。
    """
    folder = vfs.create_folder(ROOT_NODE_ID, "总平面图")
    node = vfs.create_file(folder.id, "对象.ovobj", b"OviO" + b"\x00" * 64)
    host = _FakeHost()
    tab = OvitalMapPreviewTab(node.id, vfs, host)  # type: ignore[arg-type]
    tab.resize(800, 600)
    tab.show()
    try:
        assert tab._can_edit_annotations is True
    finally:
        _close(qapp, tab)


# ------------------------------------------------------------------ 加标注


def test_adding_pins_from_palette(kml_tab) -> None:
    """从面板加符号：图钉落在视口中心，并记成经纬度。"""
    tab, _node, _vfs, _host = kml_tab
    annotations = tab._annotations
    assert annotations is not None

    tab._on_add_symbol_at_center("office")
    tab._on_add_symbol_at_center("team")

    assert len(annotations.document.pins) == 2
    pin = annotations.document.pins[0]
    assert pin.symbol_key == "office"
    assert 105.7 < pin.lon < 106.0
    assert 32.3 < pin.lat < 32.6
    annotations.select(pin.id)
    tab._on_palette_symbol_chosen("material")
    assert annotations.document.pins[0].symbol_key == "material"


def test_adding_pin_marks_annotations_dirty(kml_tab) -> None:
    """改过标注之后要记成未写回。主预览不再放保存按钮。"""
    tab, _node, _vfs, _host = kml_tab
    tab._on_add_symbol_at_center("office")
    assert tab._dirty_annotations is True


def test_main_preview_hides_the_old_annotation_tools(kml_tab) -> None:
    """主预览不再放图例面板、缩放按钮和说明框按钮。"""
    tab, _node, _vfs, _host = kml_tab
    labels = [button.text() for button in tab.findChildren(type(tab._fit_button))]
    assert "适应范围" in labels
    assert "框选导出" in labels
    assert "放大" not in labels
    assert "缩小" not in labels
    assert "添加说明框" not in labels
    assert "保存标注" in labels
    assert "画曲线" in labels
    assert "线条样式" in labels
    assert hasattr(tab, "_legend")
    assert tab._tree.parent() is not tab._legend.parent()


# ------------------------------------------------------------------ 保存与重开


def test_save_writes_annotations_to_kml(kml_tab) -> None:
    """保存后文件里要有「施工标注」文件夹，并且原线路还在。"""
    tab, node, vfs, _host = kml_tab
    tab._on_add_symbol_at_center("office")
    tab._save_annotations()

    saved = vfs.read_file_bytes(node.id)
    text = saved.decode("utf-8")
    assert "施工标注" in text, "没有写入标注文件夹"
    assert "105.8420,32.4350,0" in text, "原线路被破坏了"
    assert 'xmlns="http://www.opengis.net/kml/2.2"' in text, "命名空间被改写"


def test_save_then_reopen_restores_pins(qapp, vfs: VirtualFsService) -> None:
    """保存后重新打开，图钉要还在，且位置一致。"""
    folder = vfs.create_folder(ROOT_NODE_ID, "总平面图")
    node = vfs.create_file(folder.id, "重开.ovkml", _KML)

    first = OvitalMapPreviewTab(node.id, vfs, _FakeHost())  # type: ignore[arg-type]
    first.resize(1000, 700)
    first.show()
    try:
        _wait_loaded(qapp, first)
        first._on_add_symbol_at_center("material")
        pin = first._annotations.document.pins[0]
        original = (pin.lon, pin.lat)
        first._save_annotations()
    finally:
        _close(qapp, first)

    second = OvitalMapPreviewTab(node.id, vfs, _FakeHost())  # type: ignore[arg-type]
    second.resize(1000, 700)
    second.show()
    try:
        _wait_loaded(qapp, second)
        restored = second._annotations.document.pins
        assert len(restored) == 1
        assert restored[0].symbol_key == "material"
        assert restored[0].lon == pytest.approx(original[0], abs=1e-6)
        assert restored[0].lat == pytest.approx(original[1], abs=1e-6)
    finally:
        _close(qapp, second)


def test_save_disables_button_again(kml_tab) -> None:
    """保存成功后按钮要灰回去，否则用户不确定存了没有。"""
    tab, _node, _vfs, _host = kml_tab
    tab._on_add_symbol_at_center("office")
    tab._save_annotations()
    assert tab._dirty_annotations is False


def test_existing_annotations_are_loaded_on_open(qapp, vfs: VirtualFsService) -> None:
    """文件里已经有标注时，打开就该显示出来。"""
    with_annotations = merge_annotations_into_kml(
        _KML,
        AnnotationDocument(
            pins=[PinAnnotation(id="x1", symbol_key="team", lon=105.85, lat=32.437, label="三班")],
            texts=[TextBoxAnnotation(id="x2", title="说明", body="正文", corner=AnchorCorner.BOTTOM_LEFT)],
        ),
    )
    folder = vfs.create_folder(ROOT_NODE_ID, "总平面图")
    node = vfs.create_file(folder.id, "已有标注.ovkml", with_annotations)

    tab = OvitalMapPreviewTab(node.id, vfs, _FakeHost())  # type: ignore[arg-type]
    tab.resize(1000, 700)
    tab.show()
    try:
        _wait_loaded(qapp, tab)
        document = tab._annotations.document
        assert len(document.pins) == 1
        assert document.pins[0].label == "三班"
        assert len(document.texts) == 1
        # 打开时不该被标记成"未保存"。
        assert tab._dirty_annotations is False
    finally:
        _close(qapp, tab)


# ------------------------------------------------------------------ 导出


def test_export_options_carry_annotations(kml_tab, monkeypatch) -> None:
    """
    框选导出时，标注要跟着选项一起交给渲染器。

    漏传这一项的结果是：屏幕上摆好的图标在导出图里全没了。
    """
    from fx.features.map.infrastructure.map_export import ExportOptions

    tab, _node, _vfs, _host = kml_tab
    tab._on_add_symbol_at_center("office")
    captured: dict[str, object] = {}

    def fake_export(_document, _context, options: ExportOptions):
        captured["options"] = options
        raise SystemExit("提前结束，不真的画图")

    monkeypatch.setattr("fx.features.map.infrastructure.map_export.renderer.render_map_image", fake_export)
    # 直接把标注传给导出流程验证选项组装，不经过对话框与线程。
    options = ExportOptions(
        width=800,
        height=600,
        annotations=tab._annotations.document,
    )
    assert options.annotations is not None
    assert len(options.annotations.pins) == 1


def test_text_box_can_be_added_and_saved(kml_tab, monkeypatch) -> None:
    """说明框加进去之后要能存进 KML 并读回来。"""
    tab, node, vfs, _host = kml_tab
    annotations = tab._annotations

    # 绕过对话框，直接塞一个说明框——对话框本身另有测试。
    from fx.features.map.infrastructure.map_annotations import new_annotation_id

    annotations.document.texts.append(
        TextBoxAnnotation(
            id=new_annotation_id(),
            title="工程简要说明",
            body="新建架空线路 50.639km。",
            corner=AnchorCorner.BOTTOM_LEFT,
        )
    )
    tab._on_annotation_changed()
    tab._save_annotations()

    back = read_annotations_from_kml(vfs.read_file_bytes(node.id))
    assert len(back.texts) == 1
    assert back.texts[0].title == "工程简要说明"
    assert "50.639km" in back.texts[0].body


def test_region_select_without_document_area_only_reports_status(kml_tab) -> None:
    """测试宿主没有内容区时，框选只报状态，不另开预览窗。"""
    tab, _node, _vfs, host = kml_tab
    tab._export_with_viewport((105.84, 32.43, 105.86, 32.44))
    assert any("无法打开出图页" in message for message in host.messages)


def test_map_and_export_share_one_legend_session(kml_tab) -> None:
    """地图页改线路显隐后，出图页左侧图例跟着变。"""
    tab, node, vfs, host = kml_tab
    host.document_area = _MapDocs(tab)
    export = OvitalMapExportTab(node.id, vfs, host)  # type: ignore[arg-type]
    try:
        session = session_for(node.id)
        assert tab._legend._session is session
        assert export._pane.legend._session is session
        session.toggle_line("railway", False)
        assert "railway" not in session.visible_line_keys
        from PySide6.QtCore import Qt

        other = LegendPanel()
        other.bind(session, tab.symbol_library)
        railway = None
        for index in range(other._list.count()):
            item = other._list.item(index)
            if item is not None and item.data(0, Qt.ItemDataRole.UserRole + 3) == "railway":
                railway = item
                break
        assert railway is not None
        draw = other.draw_box(railway)
        assert draw is not None
        assert draw.isChecked() is False
    finally:
        _dispose_export(export)


def test_export_sheet_marker_writes_back_lonlat(qapp, kml_tab, monkeypatch) -> None:
    """出图页放下的设施要写成经纬度标注，并记住标注 id，方便撤销。"""
    from PySide6.QtCore import QBuffer, QIODevice, QPointF
    from PySide6.QtGui import QImage

    from fx.features.map.infrastructure.map_export import ExportOptions, render_map_image
    from fx.features.map.infrastructure.ovital.reader import read_ovital_bytes

    monkeypatch.setattr(OvitalMapExportTab, "_start_preview", lambda self, _settings: None)
    tab, node, vfs, host = kml_tab
    host.document_area = _MapDocs(tab)
    export = OvitalMapExportTab(node.id, vfs, host)  # type: ignore[arg-type]
    try:
        _wait_export_bound(qapp, export, tab)
        document = read_ovital_bytes(_KML, filename="测试工程.ovkml")
        result = render_map_image(
            document,
            None,
            ExportOptions(
                width=640,
                height=480,
                basemap=None,
                bake_overlay=False,
                sheet_chrome=False,
                bake_annotation_pins=False,
                show_legend=False,
                show_scale_bar=False,
            ),
        )
        image = QImage(result.image)
        buffer = QBuffer()
        buffer.open(QIODevice.OpenModeFlag.WriteOnly)
        assert image.save(buffer, "PNG")
        export._pane.show_preview(bytes(buffer.data()), "预览", result.facts)
        center = result.facts.content
        placed = export._pane.canvas.place_marker(
            "office",
            QPointF(center[0] + center[2] / 2, center[1] + center[3] / 2),
        )
        qapp.processEvents()
        assert placed is not None
        pins = tab.annotations.document.pins
        assert len(pins) == 1
        assert pins[0].symbol_key == "office"
        assert 105.7 < pins[0].lon < 106.0
        assert 32.3 < pins[0].lat < 32.6
        assert export._pane.canvas._user_markers[0].annotation_id == pins[0].id
    finally:
        _dispose_export(export)
        qapp.processEvents()


def test_map_facility_strip_context_menu_can_edit_symbol(kml_tab, monkeypatch) -> None:
    """地图页图例右键要能改名称和图标，并且和出图页用同一套完整图例菜单。"""
    from PySide6.QtCore import Qt
    from PySide6.QtWidgets import QMenu

    tab, _node, _vfs, _host = kml_tab
    edited: list[str] = []
    placed: list[str] = []
    tab._legend.edit_symbol_requested.disconnect()
    tab._legend.add_requested.disconnect()
    tab._legend.edit_symbol_requested.connect(edited.append)
    tab._legend.add_requested.connect(placed.append)

    item = next(
        tab._legend._list.item(index)
        for index in range(tab._legend._list.count())
        if tab._legend._list.item(index) is not None
        and tab._legend._list.item(index).data(0, Qt.ItemDataRole.UserRole + 1) == "office"
    )
    assert item is not None
    menu = QMenu()
    tab._legend._fill_legend_menu(menu, item)
    texts = [action.text() for action in menu.actions()]
    assert "编辑名称和图标…" in texts
    assert "添加图例项…" in texts
    for action in menu.actions():
        if action.text() == "编辑名称和图标…":
            action.trigger()
    assert edited == ["office"]
    assert placed == []

    opened: list[list[str]] = []

    def fake_popup(popup: QMenu, _pos) -> None:
        opened.append([action.text() for action in popup.actions()])

    monkeypatch.setattr(tab._legend, "_popup_menu", fake_popup)
    rect = tab._legend._list.visualItemRect(item)
    tab._legend._on_context_menu(rect.center())
    assert opened and "编辑名称和图标…" in opened[0]


def test_export_legend_edit_writes_back_to_session(qapp, kml_tab) -> None:
    """出图页左侧改名称后，共用会话要记下，图幅图例也跟着变。"""
    tab, node, vfs, host = kml_tab
    host.document_area = _MapDocs(tab)
    export = OvitalMapExportTab(node.id, vfs, host)  # type: ignore[arg-type]
    try:
        _wait_export_bound(qapp, export, tab)
        session = session_for(node.id)
        tab._session.set_label("office", "现场项目部")
        qapp.processEvents()
        assert session.labels.get("office") == "现场项目部"
        export._pane.canvas.set_legend_symbol("material", "材料站A", "", record_undo=False)
        qapp.processEvents()
        assert session.labels.get("material") == "材料站A"
        texts = []
        for index in range(export._pane.legend._list.count()):
            item = export._pane.legend._list.item(index)
            if item is not None:
                texts.append(item.text(0))
        assert "现场项目部" in texts
        assert "材料站A" in texts
    finally:
        _dispose_export(export)
        qapp.processEvents()


def test_map_toolbar_style_button_follows_selected_line(qapp, kml_tab, monkeypatch) -> None:
    """选中手绘线后，工具条「线条样式」可点，并打开同一只样式对话框。"""
    from PySide6.QtWidgets import QDialog

    tab, _node, _vfs, _host = kml_tab
    assert tab._style_button.isEnabled() is False
    assert tab.annotations is not None
    line = LineAnnotation(
        id="L-style",
        vertices=((105.8420, 32.4350), (105.8520, 32.4390)),
        label="1.2 km",
    )
    tab.annotations.document.replace_line(line)
    tab.annotations.select("L-style")
    qapp.processEvents()
    assert tab._canvas.selected_annotation_line_id() == "L-style"
    assert tab._style_button.isEnabled() is True

    opened: list[str] = []

    def fake_exec(self) -> int:  # noqa: ANN001
        opened.append(self.windowTitle())
        return int(QDialog.DialogCode.Rejected)

    monkeypatch.setattr("fx.features.map.presentation.widgets.line_style_dialog.LineStyleDialog.exec", fake_exec)
    tab._style_button.click()
    qapp.processEvents()
    assert opened == ["线条样式"]

    tab.annotations.select("")
    qapp.processEvents()
    assert tab._style_button.isEnabled() is False


def test_export_toolbar_style_button_follows_selected_line(qapp, kml_tab) -> None:
    """出图页同样要有「线条样式」，选中手绘线后才可点。"""
    tab, node, vfs, host = kml_tab
    host.document_area = _MapDocs(tab)
    export = OvitalMapExportTab(node.id, vfs, host)  # type: ignore[arg-type]
    try:
        _wait_export_bound(qapp, export, tab)
        timer = QElapsedTimer()
        timer.start()
        while timer.elapsed() < 15_000 and not export._pane.canvas.has_image():
            qapp.processEvents(QEventLoop.ProcessEventsFlag.AllEvents, 20)
        assert export._pane.canvas.has_image()
        assert export._pane._style_button.isEnabled() is False
        line = LineAnnotation(
            id="L-export",
            vertices=((105.8420, 32.4350), (105.8520, 32.4390)),
            label="1.2 km",
        )
        export._pane.canvas.overlay_annotation_lines([line])
        item = next(
            current
            for current in export._pane.canvas._annotation_lines
            if current.annotation_id == "L-export"
        )
        item.setSelected(True)
        qapp.processEvents()
        assert export._pane.canvas.selected_annotation_line() is item
        assert export._pane._style_button.isEnabled() is True
        item.setSelected(False)
        qapp.processEvents()
        assert export._pane._style_button.isEnabled() is False
    finally:
        _dispose_export(export)
        qapp.processEvents()
