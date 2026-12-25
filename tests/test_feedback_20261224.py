"""24 日截图反馈：周边线、图标尺寸、设施增删、说明贴边、点位写回、打包 DWG。"""

from __future__ import annotations

from pathlib import Path

import pytest
from PySide6.QtCore import QPointF
from PySide6.QtWidgets import QApplication

from fx.features.crossing_net.domain.crossing_net import POINT_FIELDS, CrossingNetPrefs, CrossingPointKind, XY
from fx.features.crossing_net.infrastructure.points_store import build_crossing_point_bytes
from fx.core.document.excel.service import SpreadsheetService
from fx.features.map.infrastructure.map_annotations.model import PinAnnotation
from fx.features.map.infrastructure.map_annotations.symbols import SymbolLibrary
from fx.features.map.infrastructure.map_context.overpass import fetch_context
from fx.features.map.infrastructure.map_export import ExportOptions, ImageFormat, render_map_image
from fx.features.map.infrastructure.map_export.renderer import (
    NOTE_SIDE_GAP,
    default_note_origin,
    fit_note_beside_legend,
)
from fx.features.map.infrastructure.ovital import read_ovital_bytes
from fx.features.map.presentation.dialogs.export_settings_dialog import MapExportSettings
from fx.features.map.presentation.legend_sync import sync_library_from_session
from fx.features.map.presentation.sheet_session import MapSheetSession
from fx.features.map.presentation.widgets.annotation_controller import InteractionMode
from fx.features.map.presentation.widgets.map_name_tree import MapNameTree
from fx.features.map.presentation.widgets.map_canvas import OvitalMapCanvas
from fx.features.map.presentation.widgets.sheet_preview_canvas import ExportPreviewCanvas
from fx.features.map.presentation.widgets.sheet_preview_items import FactLineItem


_GUANGYUAN = Path(
    r"F:\ai20260401\fx\.fx\workspaces\4c1089b5-fc77-4ba2-af20-9502a44bedc5"
    r"\data\blobs\db21b707-f527-4286-8677-a6de20939199"
)
_DATE_XLSX = Path(
    r"F:\ai20260401\fx\.fx\workspaces\4c1089b5-fc77-4ba2-af20-9502a44bedc5"
    r"\data\blobs\9594591b-41dc-4d90-8f7b-e24e3960ea44"
)


@pytest.fixture
def annotated_canvas(qapp, tmp_path):  # noqa: ARG001
    """带一条线、已开启标注层的画布。"""
    document = read_ovital_bytes(
        b"""<?xml version="1.0" encoding="UTF-8"?>
<kml xmlns="http://www.opengis.net/kml/2.2"><Document>
<Placemark><name>L</name><LineString><coordinates>105.84,32.43,0 105.86,32.43,0</coordinates></LineString></Placemark>
</Document></kml>""",
        filename="t.ovkml",
    )
    canvas = OvitalMapCanvas(basemap=False)
    canvas.resize(1000, 800)
    canvas.set_document(document)
    canvas.fit_view()
    controller = canvas.enable_annotations(SymbolLibrary(tmp_path / "symbols"))
    return canvas, controller


def test_checked_surrounding_layers_still_fetch_when_legacy_flag_off() -> None:
    """图层表勾了周边线时就要取数。旧的隐藏开关不能把画出勾选挡掉。"""
    settings = MapExportSettings(
        width=1600,
        height=1200,
        image_format=ImageFormat.PNG,
        basemap=None,
        overlay=None,
        include_context=False,
        show_labels=True,
        show_legend=True,
        show_scale_bar=False,
        title="测试",
        visible_line_keys=("route", "highway", "national"),
        visible_place_keys=(),
    )
    assert settings.fetch_surroundings is True


def test_boxed_preview_draws_checked_surrounding_lines(qapp) -> None:  # noqa: ARG001
    """框选预览勾选画出后，周边线要出现在图幅对象里，不能只剩线路路径。"""
    if not _GUANGYUAN.is_file():
        pytest.skip("没有广元地图样本")
    from fx.features.map.infrastructure.ovital.projection import WebMercatorProjector
    from fx.features.map.presentation.workers.map_export_worker import surrounding_query_bounds

    document = read_ovital_bytes(_GUANGYUAN.read_bytes(), filename="g.ovkml")
    projector = WebMercatorProjector(document.source_crs)
    xs: list[float] = []
    ys: list[float] = []
    for feature in document.features:
        if "至亭巴线" not in (feature.folder or "") and "至亭巴线" not in (feature.name or ""):
            continue
        for part in feature.parts:
            for lon, lat in part.vertices:
                x, y = projector.project_one(lon, lat)
                xs.append(x)
                ys.append(y)
    assert xs, "广元图里应有至亭巴线"
    pad = 2500.0
    viewport = (min(xs) - pad, min(ys) - pad, max(xs) + pad, max(ys) + pad)
    keys = ("route", "highway", "national", "provincial", "county", "track", "river", "stream", "railway")
    options = ExportOptions(
        width=960,
        height=720,
        basemap=None,
        bake_overlay=False,
        bake_annotation_pins=False,
        sheet_chrome=False,
        visible_line_keys=keys,
        viewport=viewport,
        source_crs=document.source_crs,
    )
    context = fetch_context(surrounding_query_bounds(document, options), allow_network=False)
    result = render_map_image(document, context, options)
    present = {line.key for line in result.facts.lines}
    assert "highway" in present
    canvas = ExportPreviewCanvas()
    canvas.resize(960, 720)
    canvas.set_visible_line_keys(keys)
    canvas.set_sheet(result.image, "", result.facts)
    visible = {
        item.style_key
        for item in (canvas._fact_root.childItems() if canvas._fact_root is not None else [])
        if isinstance(item, FactLineItem) and item.isVisible()
    }
    assert "route" in visible
    assert "highway" in visible
    canvas.close()


def test_symbol_size_survives_library_reload(qapp, tmp_path: Path) -> None:  # noqa: ARG001
    """图例改过的图标边长要写进符号清单，重新打开后还在。"""
    library = SymbolLibrary(tmp_path / "symbols")
    library.apply_legend_symbol("team", label="施工班组", image_path="", size_px=60)
    assert library.fallback("team").size_px == 60
    reloaded = SymbolLibrary(tmp_path / "symbols")
    assert reloaded.fallback("team").size_px == 60
    reloaded.apply_legend_symbol("team", label="施工班组", image_path="", size_px=35)
    assert SymbolLibrary(tmp_path / "symbols").fallback("team").size_px == 35


def test_session_size_sync_reports_shrink(qapp, tmp_path: Path) -> None:  # noqa: ARG001
    """从图标 60 改回 35 时，符号库也要跟着缩小。"""
    session = MapSheetSession("size-shrink", load_prefs=False)
    library = SymbolLibrary(tmp_path / "symbols")
    session.set_size("team", 60)
    sync_library_from_session(session, library)
    session.set_size("team", 35)
    assert sync_library_from_session(session, library) is True
    assert library.fallback("team").size_px == 35


def test_select_and_place_modes_can_pick_existing_pin(annotated_canvas) -> None:
    """框选或落点时点中已有设施，应选中它，而不是再落一枚或只拉框。"""
    canvas, controller = annotated_canvas
    pin = controller.add_pin("office", screen=QPointF(500, 400))
    assert pin is not None
    canvas.set_annotation_mode(InteractionMode.SELECT)
    assert controller.handle_press(QPointF(500, 400)) is True
    assert controller.selected_id == pin.id
    canvas.set_annotation_mode(InteractionMode.PLACE_PIN)
    controller.set_place_symbol("office")
    before = len(controller.document.pins)
    assert controller.handle_press(QPointF(500, 400)) is True
    assert len(controller.document.pins) == before
    assert controller.selected_id == pin.id
    assert controller.remove_selected() is True
    assert controller.document.find_pin(pin.id) is None


def test_name_tree_can_request_pin_delete(qapp) -> None:  # noqa: ARG001
    """名称树选中设施后应能发出删除，避免重复的项目部删不掉。"""
    tree = MapNameTree()
    pins = (
        PinAnnotation(id="p1", symbol_key="office", lon=105.84, lat=32.43, label="项目部"),
        PinAnnotation(id="p2", symbol_key="office", lon=105.85, lat=32.43, label="项目部"),
    )
    tree.set_pins(pins)
    deleted: list[str] = []
    tree.pin_delete_requested.connect(deleted.append)
    tree.request_delete_pin("p2")
    assert deleted == ["p2"]
    tree.close()


def test_tall_note_stays_inside_bottom_frame(qapp) -> None:  # noqa: ARG001
    """说明变高后，底边仍贴在图框内侧，不能画出下边框。"""
    width, height = 1600, 1200
    heading = "工程简要说明"
    body = "\n".join(["啥的萨达撒萨达萨达撒撒大声地洒水大的撒大萨达"] * 12)
    origin = default_note_origin(width, height, heading, body, "Microsoft YaHei")
    from fx.features.map.infrastructure.map_export.renderer import _note_layout

    *_rest, _note_width, note_height = _note_layout(
        heading,
        body,
        "Microsoft YaHei",
        width,
        sheet_height=height,
    )
    assert origin.x() >= NOTE_SIDE_GAP
    assert origin.y() + note_height <= height - NOTE_SIDE_GAP + 0.5
    assert origin.y() + note_height >= height - NOTE_SIDE_GAP - 8
    fitted_x, _fitted_width = fit_note_beside_legend(
        note_x=origin.x() + 80,
        note_width=_note_width,
        legend_left=width - 280,
        sheet_width=width,
    )
    assert fitted_x >= NOTE_SIDE_GAP


def test_empty_anchor_cells_are_written_and_preview_reads_them(qapp) -> None:  # noqa: ARG001
    """空着的锚点格写入后，表格预览要立刻读到新坐标。"""
    if not _DATE_XLSX.is_file():
        pytest.skip("没有 date.xlsx 样本")
    field = next(item for item in POINT_FIELDS if item.kind == CrossingPointKind.LEFT_NET_ANCHOR)
    table, saved = build_crossing_point_bytes(
        _DATE_XLSX.read_bytes(),
        "date.xlsx",
        "N159-N160",
        field.kind,
        XY(12.5, 34.5),
        CrossingNetPrefs(),
    )
    assert table.points[CrossingPointKind.LEFT_NET_ANCHOR] == XY(12.5, 34.5)
    frame = SpreadsheetService().load_sheet_from_bytes(
        saved,
        name="date.xlsx",
        sheet_name="跨越封网",
        max_data_rows=5,
    )
    row = frame.loc[frame["档号"].astype(str) == "N159-N160"].iloc[0]
    assert float(row["左网锚点X坐标"]) == 12.5
    assert float(row["左网锚点Y坐标"]) == 34.5


def test_pyinstaller_collects_cad_preview_packages() -> None:
    """打包参数必须带上 cadcore 和 cad_editor，否则 exe 里点 DWG 会落到外部程序。"""
    text = Path(__file__).resolve().parents[1].joinpath("noxfile.py").read_text(encoding="utf-8")
    assert "cadcore" in text
    assert "cad_editor" in text


def test_map_canvas_cache_tracks_symbol_size(qapp, tmp_path: Path) -> None:  # noqa: ARG001
    """符号尺寸变了，地图静止缓存要失效，缩小后的图标才能画出来。"""
    from fx.features.map.infrastructure.ovital import read_ovital_bytes

    canvas = OvitalMapCanvas(basemap=False)
    canvas.resize(400, 300)
    document = read_ovital_bytes(
        b"""<?xml version="1.0" encoding="UTF-8"?>
<kml xmlns="http://www.opengis.net/kml/2.2"><Document>
<Placemark><name>L</name><LineString><coordinates>105.84,32.43,0 105.85,32.44,0</coordinates></LineString></Placemark>
</Document></kml>""",
        filename="t.ovkml",
    )
    canvas.set_document(document)
    library = SymbolLibrary(tmp_path / "symbols")
    controller = canvas.enable_annotations(library)
    controller.add_pin("team", screen=QPointF(200, 150))
    canvas.show()
    QApplication.processEvents()
    canvas.grab()
    assert canvas._cache is not None
    library.apply_legend_symbol("team", label="施工班组", image_path="", size_px=60)
    canvas.invalidate_symbol_cache()
    assert canvas._cache is None
    canvas.close()
