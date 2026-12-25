"""出图页先出预览，确认后再按输出尺寸保存。"""

from __future__ import annotations

import pytest
from PySide6.QtCore import QBuffer, QElapsedTimer, QEventLoop, QIODevice, QPointF, QSettings
from PySide6.QtGui import QColor, QImage
from PySide6.QtTest import QTest

from fx.features.map.infrastructure.map_export import ExportOptions
from fx.features.map.infrastructure.map_export.sheet_edit import TextStyle
from fx.core.vfs.service import ROOT_NODE_ID, VirtualFsService
from fx.features.map.presentation.dialogs.export_preview_dialog import ExportPreviewCanvas, MapExportPreviewDialog, preview_pixel_size
from fx.features.map.presentation.dialogs.export_settings_dialog import MapExportSettingsDialog
from fx.features.map.presentation.workers.map_export_worker import MapExportWorker


@pytest.fixture(autouse=True)
def isolated_export_prefs(tmp_path, monkeypatch: pytest.MonkeyPatch) -> QSettings:
    """预览配置写到临时文件，避免测试改到用户本机上记住的导出设置。"""
    store = QSettings(str(tmp_path / "map_export_preview.ini"), QSettings.Format.IniFormat)
    from fx.presentation.adapters.qt_settings import QtSettingsStore

    monkeypatch.setattr("fx.features.map.presentation.export_prefs.user_settings", lambda: QtSettingsStore(store))
    return store

_KML = """<?xml version="1.0" encoding="UTF-8"?>
<kml xmlns="http://www.opengis.net/kml/2.2"><Document>
<Placemark><name>线</name><LineString><coordinates>
105.8420,32.4350,0 105.8620,32.4370,0
</coordinates></LineString></Placemark>
</Document></kml>
""".encode()


def test_preview_pixel_size_keeps_aspect_and_does_not_upscale() -> None:
    """预览长边收到 960，小图保持原尺寸。"""
    assert preview_pixel_size(1600, 1200) == (960, 720)
    assert preview_pixel_size(1200, 1600) == (720, 960)
    assert preview_pixel_size(400, 300) == (400, 300)


def test_settings_dialog_keeps_offline_switch_on_the_render_options(qapp) -> None:
    """完全离线要传到渲染选项，底图才不会再去联网。"""
    dialog = MapExportSettingsDialog(default_title="线路")
    assert dialog.settings().title == "线路"
    assert dialog.settings().note_heading == ""
    assert dialog.settings().show_scale_bar is True
    assert dialog.settings().basemap is not None
    assert dialog.settings().to_options().allow_network is True
    dialog._panel._no_network.setChecked(True)
    assert dialog.settings().allow_network is False
    assert dialog.settings().to_options().allow_network is False


def test_preview_hint_is_short_and_keeps_details_on_tooltip(qapp) -> None:
    """出图页顶部只留一句短提示，缩放平移等说明放在悬停提示里。"""
    dialog = MapExportPreviewDialog(default_title="现场")
    try:
        hints = [
            label.text()
            for label in dialog.findChildren(type(dialog._status))
            if "预览可缩放" in label.text()
        ]
        assert hints == ["预览可缩放、平移。具体操作见各控件的悬停提示。"]
        tooltip_owner = next(
            label
            for label in dialog.findChildren(type(dialog._status))
            if label.text() == hints[0]
        )
        assert "滚轮缩放" in tooltip_owner.toolTip()
        assert "Delete" in dialog._canvas.toolTip()
    finally:
        dialog.close()


def test_preview_dialog_requests_a_render_when_shown(qapp) -> None:
    """打开预览窗就要出第一张图，不用再点一次生成。"""
    dialog = MapExportPreviewDialog(default_title="现场")
    seen: list[object] = []
    dialog.preview_requested.connect(seen.append)
    dialog.show()
    qapp.processEvents()
    try:
        assert len(seen) == 1
        settings = seen[0]
        assert settings.title == "现场"  # type: ignore[attr-defined]
        assert settings.note_heading == "工程简要说明"  # type: ignore[attr-defined]
        assert settings.note_body == ""  # type: ignore[attr-defined]
        assert (settings.width, settings.height) == (1600, 1200)  # type: ignore[attr-defined]
        assert settings.basemap is None  # type: ignore[attr-defined]
        assert settings.show_scale_bar is False  # type: ignore[attr-defined]
        assert dialog._save.isEnabled() is False
    finally:
        dialog.close()


def test_preview_dialog_shows_image_and_refreshes_after_option_change(qapp) -> None:
    """预览字节能画出来；改一个会进图的选项后，会再要一次预览。"""
    dialog = MapExportPreviewDialog()
    seen: list[object] = []
    dialog.preview_requested.connect(seen.append)
    dialog.show()
    qapp.processEvents()
    try:
        image = QImage(24, 16, QImage.Format.Format_RGB32)
        image.fill(0x336699)
        buffer = QBuffer()
        buffer.open(QIODevice.OpenModeFlag.WriteOnly)
        assert image.save(buffer, "PNG")
        dialog.show_preview(bytes(buffer.data()), "960×720 像素")
        assert dialog._save.isEnabled() is True
        assert dialog._status.text() == "960×720 像素"
        assert dialog._canvas._image.isNull() is False

        dialog._panel._context.setChecked(not dialog._panel._context.isChecked())
        QTest.qWait(500)
        assert len(seen) == 2
    finally:
        dialog.close()


def test_title_edit_updates_the_layer_without_redrawing_the_map(qapp) -> None:
    """改图名只动图面上的文字层，不再整张重画。"""
    dialog = MapExportPreviewDialog(default_title="现场")
    seen: list[object] = []
    dialog.preview_requested.connect(seen.append)
    dialog.show()
    qapp.processEvents()
    try:
        image = QImage(320, 240, QImage.Format.Format_RGB32)
        image.fill(QColor("#ffffff"))
        buffer = QBuffer()
        buffer.open(QIODevice.OpenModeFlag.WriteOnly)
        assert image.save(buffer, "PNG")
        dialog.show_preview(bytes(buffer.data()), "预览")
        assert dialog._canvas._title.isVisible()
        dialog._panel._title.setCurrentText("施工现场平面布置图")
        QTest.qWait(500)
        assert len(seen) == 1
        assert dialog._canvas._title._text == "施工现场平面布置图"
        assert dialog._canvas._frame.isVisible()
    finally:
        dialog.close()


def test_preview_prefs_return_next_time_without_replacing_the_title(qapp) -> None:
    """预览页记住底图、线宽和文字样式。图名仍跟当前文件走。"""
    first = MapExportPreviewDialog(default_title="现场甲")
    first.show()
    qapp.processEvents()
    try:
        first._panel._basemap.setCurrentIndex(0)
        first._canvas.set_line_style("route", "#008800", 2.5)
        first._canvas._text_style = TextStyle("SimSun", 22, True, True, "#112233")
        first._persist_prefs()
    finally:
        first.close()

    second = MapExportPreviewDialog(default_title="现场乙")
    second.show()
    qapp.processEvents()
    try:
        settings = second._panel.settings()
        assert settings.title == "现场乙"
        assert settings.basemap is not None
        assert settings.show_scale_bar is False
        route = next(item for item in second._canvas.edits().line_styles if item[0] == "route")
        assert route[1:] == ("#008800", 2.5)
        style = second._canvas.text_style
        assert (style.family, style.pixel_size, style.bold, style.italic, style.color) == (
            "SimSun",
            22,
            True,
            True,
            "#112233",
        )
    finally:
        second.close()


def test_preview_canvas_zooms_around_the_cursor(qapp) -> None:
    """滚轮放大后，光标下的图上位置还在光标下。"""
    canvas = ExportPreviewCanvas()
    canvas.resize(400, 300)
    image = QImage(200, 100, QImage.Format.Format_RGB32)
    image.fill(QColor("#ffffff"))
    canvas.set_image(image, "")
    before = canvas._scale
    cursor = QPointF(120, 80)
    image_x = (cursor.x() - canvas._origin.x()) / canvas._scale
    canvas.zoom_at(cursor, 2)
    assert canvas._scale > before
    assert (cursor.x() - canvas._origin.x()) / canvas._scale == pytest.approx(image_x, abs=0.01)


def test_reused_context_does_not_query_overpass(qapp, vfs: VirtualFsService, monkeypatch) -> None:
    """预览已经拿过周边要素时，再画一版不能再去查 Overpass。"""

    def fail_fetch(*_args, **_kwargs):
        raise AssertionError("复用周边要素时不应再查询")

    monkeypatch.setattr("fx.features.map.presentation.workers.map_export_worker.fetch_context", fail_fetch)
    folder = vfs.create_folder(ROOT_NODE_ID, "地图")
    node = vfs.create_file(folder.id, "预览.ovkml", _KML)
    worker = MapExportWorker(
        vfs,
        node.id,
        node.name,
        ExportOptions(width=640, height=480, basemap=None),
        fetch_surroundings=True,
        reuse_context=True,
        prepared_context=None,
    )
    captured: dict[str, object] = {}
    failures: list[str] = []
    worker.finished_ok.connect(lambda result, payload: captured.update(result=result, payload=payload))
    worker.failed.connect(failures.append)
    worker.start()
    timer = QElapsedTimer()
    timer.start()
    while timer.elapsed() < 30_000 and worker.isRunning():
        qapp.processEvents(QEventLoop.ProcessEventsFlag.AllEvents, 30)
    worker.wait(5000)
    qapp.processEvents(QEventLoop.ProcessEventsFlag.AllEvents, 50)
    if failures:
        pytest.fail(failures[0])
    image = QImage.fromData(captured["payload"])  # type: ignore[arg-type]
    assert not image.isNull()
    assert (image.width(), image.height()) == (640, 480)
