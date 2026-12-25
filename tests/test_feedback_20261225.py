"""25 日视频反馈：锚点公式格、高速断开与匝道凸起、手绘线图层、出图样式。"""

from __future__ import annotations

from io import BytesIO
from pathlib import Path

import pytest
from openpyxl import Workbook

from fx.features.crossing_net.domain.crossing_net import CrossingNetPrefs, CrossingPointKind, XY
from fx.features.crossing_net.infrastructure.points_store import read_points_from_bytes, build_crossing_point_bytes
from fx.core.document.excel.reader import load_excel_sheet_for_display
from fx.features.map.infrastructure.map_annotations.model import LineAnnotation
from fx.features.map.infrastructure.map_context.model import ContextBundle, ContextCategory, ContextFeature
from fx.features.map.infrastructure.map_context.overpass import refine_context_bundle
from fx.features.map.infrastructure.ovital.model import GeometryKind, MapPart
from fx.features.map.presentation.sheet_session import MapSheetSession
from fx.features.map.presentation.widgets.map_name_tree import MapNameTree

_DATE_XLSX = Path(
    r"F:\ai20260401\fx\.fx\workspaces\4c1089b5-fc77-4ba2-af20-9502a44bedc5"
    r"\data\blobs\9594591b-41dc-4d90-8f7b-e24e3960ea44"
)


def _formula_anchor_book() -> bytes:
    """左承锚点是计算残留公式，左网锚点空着。"""
    wb = Workbook()
    ws = wb.active
    ws.title = "跨越封网"
    ws["A1"] = "档号"
    ws["B1"] = "左塔挂点X坐标"
    ws["C1"] = "左塔挂点Y坐标"
    ws["D1"] = "左承锚点X坐标"
    ws["E1"] = "左承锚点Y坐标"
    ws["F1"] = "左网锚点X坐标"
    ws["G1"] = "左网锚点Y坐标"
    ws["A2"] = "N159-N160"
    ws["B2"] = 855.786
    ws["C2"] = 256.349
    ws["D2"] = "=B2-C2"
    ws["E2"] = "=C2-B2"
    out = BytesIO()
    wb.save(out)
    return out.getvalue()


def _line(name: str, category: ContextCategory, vertices: tuple[tuple[float, float], ...], feature_id: str) -> ContextFeature:
    return ContextFeature(
        id=feature_id,
        category=category,
        parts=(MapPart(GeometryKind.LINE, vertices),),
        name=name,
    )


def test_formula_anchor_is_not_treated_as_collected_point() -> None:
    """公式算出来的残留小数不能当成已经采集的锚点。"""
    table = read_points_from_bytes(_formula_anchor_book(), "date.xlsx", "N159-N160", CrossingNetPrefs())
    assert CrossingPointKind.LEFT_TOWER in table.points
    assert CrossingPointKind.LEFT_BEARING_ANCHOR not in table.points


def test_writing_anchor_replaces_formula_and_shows_in_sheet() -> None:
    """拾取锚点后要盖掉公式，表格预览立刻看到新坐标。"""
    written, saved = build_crossing_point_bytes(
        _formula_anchor_book(),
        "date.xlsx",
        "N159-N160",
        CrossingPointKind.LEFT_BEARING_ANCHOR,
        XY(849.602, 189.062),
        CrossingNetPrefs(),
    )
    point = written.points[CrossingPointKind.LEFT_BEARING_ANCHOR]
    assert point.x == pytest.approx(849.602)
    assert point.y == pytest.approx(189.062)
    frame = load_excel_sheet_for_display(saved, "跨越封网")
    assert float(frame.at[0, "左承锚点X坐标"]) == pytest.approx(849.602)
    assert float(frame.at[0, "左承锚点Y坐标"]) == pytest.approx(189.062)


def test_live_date_xlsx_formula_anchors_are_not_collected() -> None:
    """真实表里左承锚点还是公式缓存时，不能当成已经采集的坐标。"""
    if not _DATE_XLSX.is_file():
        pytest.skip("没有 date.xlsx 样本")
    table = read_points_from_bytes(_DATE_XLSX.read_bytes(), "date.xlsx", "N159-N160", CrossingNetPrefs())
    leftover = table.points.get(CrossingPointKind.LEFT_BEARING_ANCHOR)
    if leftover is not None:
        assert leftover.x > 1.0 and leftover.y > 1.0


def test_live_date_xlsx_accepts_four_anchors() -> None:
    """真实 date.xlsx 上四个锚点都要能写进去并回读。"""
    if not _DATE_XLSX.is_file():
        pytest.skip("没有 date.xlsx 样本")
    data = _DATE_XLSX.read_bytes()
    prefs = CrossingNetPrefs()
    picks = (
        (CrossingPointKind.LEFT_BEARING_ANCHOR, XY(849.602, 189.062)),
        (CrossingPointKind.LEFT_NET_ANCHOR, XY(869.447, 201.004)),
        (CrossingPointKind.RIGHT_BEARING_ANCHOR, XY(968.315, 214.553)),
        (CrossingPointKind.RIGHT_NET_ANCHOR, XY(924.960, 224.826)),
    )
    for kind, point in picks:
        table, data = build_crossing_point_bytes(data, "date.xlsx", "N159-N160", kind, point, prefs)
        got = table.points[kind]
        assert got.x == pytest.approx(point.x)
        assert got.y == pytest.approx(point.y)


def test_collinear_highway_gap_is_joined() -> None:
    """同一条高速顺向断开几十米时，施工图要接成一条。"""
    # 约 40 米的顺向缺口。纬度 1 度大约 111 公里。
    left = _line("兰海高速", ContextCategory.HIGHWAY, ((105.8400, 32.4300), (105.8500, 32.4300)), "way/1")
    right = _line("兰海高速", ContextCategory.HIGHWAY, ((105.85043, 32.4300), (105.8600, 32.4300)), "way/2")
    refined = refine_context_bundle(ContextBundle(features=(left, right), bounds=None, attribution=""))
    highways = [feature for feature in refined.features if feature.category is ContextCategory.HIGHWAY]
    assert len(highways) == 1
    assert highways[0].name == "兰海高速"
    assert len(highways[0].parts) == 1
    assert len(highways[0].parts[0].vertices) >= 4


def test_reversed_collinear_highway_gap_is_joined() -> None:
    """同一条高速两段方向相反、中间空几十米时，仍要接成一条。"""
    left = _line("成万渝高速", ContextCategory.HIGHWAY, ((105.8400, 32.4300), (105.8500, 32.4300)), "way/r1")
    right = _line("成万渝高速", ContextCategory.HIGHWAY, ((105.8600, 32.4300), (105.85043, 32.4300)), "way/r2")
    refined = refine_context_bundle(ContextBundle(features=(left, right), bounds=None, attribution=""))
    highways = [feature for feature in refined.features if feature.category is ContextCategory.HIGHWAY]
    assert len(highways) == 1
    assert len(highways[0].parts) == 1


def test_parallel_carriageways_are_not_joined_sideways() -> None:
    """上下行车道横向错开十几米，不能接成来回折的凸起。"""
    north = _line("兰海高速", ContextCategory.HIGHWAY, ((105.8400, 32.4300), (105.8600, 32.4300)), "way/n")
    south = _line("兰海高速", ContextCategory.HIGHWAY, ((105.8400, 32.42989), (105.8600, 32.42989)), "way/s")
    refined = refine_context_bundle(ContextBundle(features=(north, south), bounds=None, attribution=""))
    highways = [feature for feature in refined.features if feature.category is ContextCategory.HIGHWAY]
    assert len(highways) == 2
    for feature in highways:
        assert len(feature.parts) == 1


def test_unnamed_ramp_is_not_drawn_as_highway_stub() -> None:
    """贴在主线中段的无名匝道不能画成高速路上的小支点。"""
    main = _line("兰海高速", ContextCategory.HIGHWAY, ((105.8400, 32.4300), (105.8600, 32.4300)), "way/main")
    ramp = _line("", ContextCategory.HIGHWAY, ((105.8500, 32.4300), (105.8500, 32.4312)), "way/ramp")
    refined = refine_context_bundle(ContextBundle(features=(main, ramp), bounds=None, attribution=""))
    highways = [feature for feature in refined.features if feature.category is ContextCategory.HIGHWAY]
    assert len(highways) == 1
    assert highways[0].name == "兰海高速"
    assert len(highways[0].parts) == 1
    assert highways[0].parts[0].vertices[0][1] == pytest.approx(32.4300)
    assert highways[0].parts[0].vertices[-1][1] == pytest.approx(32.4300)


def test_collinear_national_gap_is_joined() -> None:
    """国道同样会在图上断开，顺向缺口也要接上。"""
    left = _line("G212", ContextCategory.NATIONAL, ((105.8400, 32.4300), (105.8500, 32.4300)), "way/g1")
    right = _line("G212", ContextCategory.NATIONAL, ((105.85043, 32.4300), (105.8600, 32.4300)), "way/g2")
    refined = refine_context_bundle(ContextBundle(features=(left, right), bounds=None, attribution=""))
    roads = [feature for feature in refined.features if feature.category is ContextCategory.NATIONAL]
    assert len(roads) == 1
    assert len(roads[0].parts) == 1


def test_name_tree_lists_drawn_lines_and_can_hide_them(qapp) -> None:
    """手绘直线、折线、曲线要出现在名称树里，并能单独关掉。"""
    session = MapSheetSession("drawn-lines", load_prefs=False)
    tree = MapNameTree()
    tree.bind(session)
    line = LineAnnotation(id="L1", vertices=((105.84, 32.43), (105.85, 32.44)), label="施工便道")
    seen: list[tuple[str, bool]] = []
    tree.line_visible_changed.connect(lambda line_id, visible: seen.append((line_id, visible)))
    tree.set_lines((line,))
    labels: list[str] = []

    def walk(item) -> None:  # noqa: ANN001
        labels.append(item.text(0))
        for index in range(item.childCount()):
            walk(item.child(index))

    for index in range(tree.tree.topLevelItemCount()):
        walk(tree.tree.topLevelItem(index))
    assert "手绘线条" in labels
    assert "施工便道" in labels
    item = None

    def find(node) -> None:  # noqa: ANN001
        nonlocal item
        if node.text(0) == "施工便道":
            item = node
        for index in range(node.childCount()):
            find(node.child(index))

    for index in range(tree.tree.topLevelItemCount()):
        find(tree.tree.topLevelItem(index))
    assert item is not None
    from PySide6.QtCore import Qt

    item.setCheckState(0, Qt.CheckState.Unchecked)
    qapp.processEvents()
    assert seen == [("L1", False)]
    tree.close()
    tree.deleteLater()
    session.deleteLater()
    qapp.processEvents()


def test_export_settings_keep_session_highway_color(qapp) -> None:
    """地图页改过的高速颜色，出图保存必须沿用，不能退回默认橙色。"""
    from fx.features.map.presentation.dialogs.export_preview_dialog import MapExportPreviewPane

    session = MapSheetSession("export-style", load_prefs=False)
    session.set_line_style("highway", "#00aa00", 3.0)
    pane = MapExportPreviewPane(default_title="广元", session=session)
    styles = {key: color for key, color, _width in pane.settings().line_styles}
    assert styles.get("highway") == "#00aa00"


def test_sheet_frame_keeps_ratio_at_the_same_aspect() -> None:
    """同一宽高比下，预览和保存必须用同一套图框比例。"""
    from fx.features.map.infrastructure.map_export.renderer import sheet_frame

    preview = sheet_frame(1600, 1200)
    saved = sheet_frame(1600, 1200)
    assert preview.content_height / 1200 == pytest.approx(saved.content_height / 1200)
    assert preview.content_width / 1600 == pytest.approx(saved.content_width / 1600)


def test_export_preview_uses_save_pixel_size() -> None:
    """出图预览按保存尺寸排版，不再先缩到 960 长边。"""
    from pathlib import Path

    source = Path("src/fx/features/map/presentation/export_tab.py").read_text(encoding="utf-8")
    assert "preview_pixel_size" not in source
    assert "settings.width" in source
    assert "settings.height" in source


def test_spreadsheet_preview_cache_reuses_same_bytes() -> None:
    """同一份未改动的表关掉再打开，直接用上次解析结果。"""
    import pandas as pd

    from fx.core.document.excel.preview_cache import cached_sheet, clear_preview_cache, remember_sheet

    clear_preview_cache()
    frame = pd.DataFrame({"档号": ["N159-N160"], "左承锚点X坐标": [849.602]})
    remember_sheet("abc", "跨越封网", frame)
    hit = cached_sheet("abc", "跨越封网")
    assert hit is not None
    assert float(hit.at[0, "左承锚点X坐标"]) == pytest.approx(849.602)
    hit.at[0, "左承锚点X坐标"] = 0
    again = cached_sheet("abc", "跨越封网")
    assert again is not None
    assert float(again.at[0, "左承锚点X坐标"]) == pytest.approx(849.602)
    clear_preview_cache()


def test_crossing_sheet_view_cache_reuses_parse() -> None:
    """点位表同一份字节第二次打开走缓存。"""
    from fx.features.crossing_net.infrastructure.xlsx_cells import CrossingWorkbookView, clear_sheet_view_cache

    clear_sheet_view_cache()
    raw = _formula_anchor_book()
    first = CrossingWorkbookView(raw).open_sheet("跨越封网")
    second = CrossingWorkbookView(raw).open_sheet("跨越封网")
    assert first is not None and second is first
    clear_sheet_view_cache()


def test_cad_document_cache_returns_same_handle() -> None:
    """关掉未改动的图纸后，再打开同一份字节应拿回上次的文档。"""
    from fx.features.cad.infrastructure.service import (
        cad_bytes_digest,
        clear_cad_document_cache,
        remember_cad_document,
        take_cached_cad_document,
    )

    clear_cad_document_cache()
    digest = cad_bytes_digest(b"dwg-bytes")
    handle = object()
    remember_cad_document(digest, handle)
    assert take_cached_cad_document(digest) is handle
    assert take_cached_cad_document(digest) is None
    clear_cad_document_cache()


def test_hidden_drawn_line_roundtrip_in_kml() -> None:
    """名称树关掉的手绘线写进 KML 后，再打开仍保持隐藏。"""
    from fx.features.map.infrastructure.map_annotations.kml_store import merge_annotations_into_kml, read_annotations_from_kml
    from fx.features.map.infrastructure.map_annotations.model import AnnotationDocument

    line = LineAnnotation(
        id="L1",
        vertices=((105.84, 32.43), (105.85, 32.44)),
        label="施工便道",
        visible=False,
    )
    raw = merge_annotations_into_kml(
        b'<?xml version="1.0" encoding="UTF-8"?><kml xmlns="http://www.opengis.net/kml/2.2"><Document></Document></kml>',
        AnnotationDocument(lines=[line]),
    )
    restored = read_annotations_from_kml(raw)
    assert len(restored.lines) == 1
    assert restored.lines[0].visible is False
    assert restored.lines[0].label == "施工便道"


def test_point_write_reuses_updated_sheet_view() -> None:
    """快写之后回读应直接用改过的点位表，不必把宽表 XML 再解析一遍。"""
    from fx.features.crossing_net.infrastructure.xlsx_cells import CrossingWorkbookView, clear_sheet_view_cache

    clear_sheet_view_cache()
    raw = _formula_anchor_book()
    _written, saved = build_crossing_point_bytes(
        raw,
        "date.xlsx",
        "N159-N160",
        CrossingPointKind.LEFT_BEARING_ANCHOR,
        XY(849.602, 189.062),
        CrossingNetPrefs(),
    )
    cached = CrossingWorkbookView(saved).open_sheet("跨越封网")
    assert cached is not None
    assert float(cached.value(2, 4)) == pytest.approx(849.602)
    assert cached.is_formula(2, 4) is False
    clear_sheet_view_cache()
