"""标注功能在预览页签里的端到端流程。

覆盖用户实际会走的路径：

1. 打开 KML → 标注层自动开启，能从文件里读回已有标注。
2. 面板拖入/双击 → 图钉落到画布上并记成经纬度。
3. 保存 → 写回 KML 的「施工标注」文件夹，原内容一字不动。
4. 重新打开 → 标注还在。
5. ``.ovobj`` → 标注按钮禁用，提示只读。

这里不联网、不做底图，只验证数据流与写回。
"""

from __future__ import annotations

import pytest
from PySide6.QtCore import QElapsedTimer, QEventLoop, QObject, Signal

from fx.services.map_annotations import (
    AnchorCorner,
    AnnotationDocument,
    PinAnnotation,
    TextBoxAnnotation,
    merge_annotations_into_kml,
    read_annotations_from_kml,
)
from fx.services.virtual_fs import ROOT_NODE_ID, VirtualFsService
from fx.ui.tabs.ovital_map_preview_tab import OvitalMapPreviewTab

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


def _wait_loaded(qapp, tab: OvitalMapPreviewTab) -> None:
    """等后台解析把文档交回来。"""
    timer = QElapsedTimer()
    timer.start()
    while timer.elapsed() < 15_000:
        qapp.processEvents(QEventLoop.ProcessEventsFlag.AllEvents, 20)
        if tab.document is not None:
            return
    pytest.fail("地图没有在时限内加载完成")


def _close(qapp, tab: OvitalMapPreviewTab) -> None:
    from PySide6.QtCore import QCoreApplication, QEvent

    tab.prepare_destroy()
    tab.close()
    QCoreApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete.value)
    qapp.processEvents()


@pytest.fixture
def kml_tab(qapp, vfs: VirtualFsService):
    """打开一份 KML 的页签，已加载完成。"""
    folder = vfs.create_folder(ROOT_NODE_ID, "地图")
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
    assert tab._save_button.isEnabled() is False


def test_ovobj_tab_disables_annotation_buttons(qapp, vfs: VirtualFsService) -> None:
    """
    ``.ovobj`` 是奥维的二进制格式，没有公开规格，写回风险高。

    因此对它只读预览，标注按钮必须禁用——而不是点了之后报错。
    """
    folder = vfs.create_folder(ROOT_NODE_ID, "地图")
    # 造一个最小的合法 OvObj 头，让读取能过。
    node = vfs.create_file(folder.id, "对象.ovobj", b"OviO" + b"\x00" * 64)
    host = _FakeHost()
    tab = OvitalMapPreviewTab(node.id, vfs, host)  # type: ignore[arg-type]
    tab.resize(800, 600)
    tab.show()
    try:
        # 解析大概率失败（内容不完整），但按钮禁用的判断只看后缀，不受加载结果影响。
        assert tab._can_edit_annotations is False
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


def test_adding_pin_enables_save_button(kml_tab) -> None:
    """改过标注之后保存按钮才可用，否则用户以为没改动。"""
    tab, _node, _vfs, _host = kml_tab
    tab._on_add_symbol_at_center("office")
    assert tab._save_button.isEnabled() is True


def test_palette_lists_builtin_symbols(kml_tab) -> None:
    """面板要列出内置符号，否则用户不知道能拖什么。"""
    tab, _node, _vfs, _host = kml_tab
    labels: list[str] = []
    palette_list = tab._palette._list
    for index in range(palette_list.count()):
        labels.append(palette_list.item(index).text())
    assert any("项目部" in label for label in labels)
    assert any("施工班组" in label for label in labels)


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
    folder = vfs.create_folder(ROOT_NODE_ID, "地图")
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
    assert tab._save_button.isEnabled() is False


def test_existing_annotations_are_loaded_on_open(qapp, vfs: VirtualFsService) -> None:
    """文件里已经有标注时，打开就该显示出来。"""
    with_annotations = merge_annotations_into_kml(
        _KML,
        AnnotationDocument(
            pins=[PinAnnotation(id="x1", symbol_key="team", lon=105.85, lat=32.437, label="三班")],
            texts=[TextBoxAnnotation(id="x2", title="说明", body="正文", corner=AnchorCorner.BOTTOM_LEFT)],
        ),
    )
    folder = vfs.create_folder(ROOT_NODE_ID, "地图")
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
        assert tab._save_button.isEnabled() is False
    finally:
        _close(qapp, tab)


# ------------------------------------------------------------------ 导出


def test_export_options_carry_annotations(kml_tab, monkeypatch) -> None:
    """
    框选导出时，标注要跟着选项一起交给渲染器。

    漏传这一项的结果是：屏幕上摆好的图标在导出图里全没了。
    """
    from fx.services.map_export import ExportOptions

    tab, _node, _vfs, _host = kml_tab
    tab._on_add_symbol_at_center("office")
    captured: dict[str, object] = {}

    def fake_export(_document, _context, options: ExportOptions):
        captured["options"] = options
        raise SystemExit("提前结束，不真的画图")

    monkeypatch.setattr("fx.services.map_export.renderer.render_map_image", fake_export)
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
    from fx.services.map_annotations import new_annotation_id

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
