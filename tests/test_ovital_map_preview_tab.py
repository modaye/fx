"""奥维地图预览页签：扩展名匹配、后台加载和关闭时停线程。"""

from __future__ import annotations

import pytest
from PySide6.QtCore import QElapsedTimer, QEventLoop, QObject, Signal

from fx.services.ovital import OVITAL_MIME_TYPES, OVITAL_SUFFIX_SET
from fx.services.virtual_fs import ROOT_NODE_ID, VirtualFsService
from fx.ui.tabs import OvitalMapPreviewTabProvider, build_default_special_tab_registry
from fx.ui.tabs.ovital_map_preview_tab import OvitalMapPreviewTab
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
        screen = canvas._world_to_screen(lon * canvas._cos_lat, lat)  # noqa: SLF001
        assert canvas._pick(screen.x(), screen.y()) == feature.id  # noqa: SLF001
    finally:
        _close_tab(qapp, tab)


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
