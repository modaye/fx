"""23 日两段反馈：拾取排队、国道分级、路名、河流主干、图幅留白、图例与导出。"""

from __future__ import annotations

from io import BytesIO

import pytest
from openpyxl import Workbook, load_workbook
from PySide6.QtGui import QImage

from fx.features.crossing_net.domain.crossing_net import POINT_FIELDS, CrossingNetPrefs, CrossingPointKind, XY
from fx.features.crossing_net.infrastructure.points_store import load_crossing_points
from fx.features.cad.infrastructure import is_available
from fx.features.map.infrastructure.map_context.model import ContextBundle, ContextCategory, ContextFeature
from fx.features.map.infrastructure.map_context.overpass import _category_of, parse_overpass_payload, refine_context_bundle
from fx.features.map.infrastructure.map_export import ExportOptions, render_map_image
from fx.features.map.infrastructure.map_export.renderer import layout_sheet_labels, sheet_frame
from fx.features.map.infrastructure.map_export.sheet_edit import (
    LEGEND_CELLS,
    SheetFacts,
    SheetPolyline,
    SheetView,
    construction_visible_line_keys,
    legend_cells_for_sheet,
)
from fx.features.map.infrastructure.ovital import GeometryKind, MapDocument, MapFeature, MapPart, SourceCrs
from fx.core.vfs.service import ROOT_NODE_ID, VirtualFsService
from fx.ui.tabs import build_default_special_tab_registry
from fx.features.cad.presentation.dwg_preview_tab import DwgPreviewTab
from fx.ui.tabs.tab_registry import TabOpenContext


def _document() -> MapDocument:
    """一条东西向线路，用来给出图范围。"""
    line = MapFeature(
        id="line",
        name="N159-N160",
        folder="线路",
        parts=(
            MapPart(
                GeometryKind.LINE,
                ((105.840, 32.430), (105.860, 32.430)),
            ),
        ),
    )
    return MapDocument(
        name="广元",
        source_format="ovkml",
        coordinate_note="",
        features=(line,),
        source_crs=SourceCrs.WGS84,
    )


def _workbook_bytes() -> bytes:
    """最小跨越封网表，供连续拾取写入。"""
    wb = Workbook()
    ws = wb.active
    ws.title = "跨越封网"
    ws["A1"] = "档号"
    ws["B1"] = "左塔挂点X坐标"
    ws["C1"] = "左塔挂点Y坐标"
    ws["D1"] = "A控制点X坐标"
    ws["E1"] = "A控制点Y坐标"
    ws["A2"] = "N159-N160"
    out = BytesIO()
    wb.save(out)
    return out.getvalue()


def _field(kind: CrossingPointKind):
    return next(item for item in POINT_FIELDS if item.kind is kind)


def test_trunk_g_ref_is_national_not_highway() -> None:
    """G 编号的干线是国道。OSM 常把它标成 trunk，不能收进高速公路。"""
    assert (
        _category_of({"type": "way", "tags": {"highway": "trunk", "ref": "G347", "name": "宁德线"}})
        is ContextCategory.NATIONAL
    )
    assert (
        _category_of({"type": "way", "tags": {"highway": "motorway", "ref": "G75", "name": "兰海高速"}})
        is ContextCategory.HIGHWAY
    )


def test_trunk_s_ref_is_provincial() -> None:
    """S 编号的干线是省道，不能因为标成 trunk 就进高速公路。"""
    assert (
        _category_of({"type": "way", "tags": {"highway": "trunk", "ref": "S411"}})
        is ContextCategory.PROVINCIAL
    )


def test_shared_g_and_s_ref_stays_national() -> None:
    """同一条线同时写了 G 和 S 编号时，仍进国道层。"""
    assert (
        _category_of({"type": "way", "tags": {"highway": "trunk", "ref": "G212;S206", "name": "七里大道"}})
        is ContextCategory.NATIONAL
    )


def _named_way(way_id: int, tags: dict[str, str], lon: float) -> dict[str, object]:
    """一条很短的路，用来核对国道、省道写出来的名字。"""
    return {
        "type": "way",
        "id": way_id,
        "tags": tags,
        "geometry": [
            {"lon": lon, "lat": 31.560},
            {"lon": lon + 0.002, "lat": 31.560},
        ],
    }


def test_national_and_provincial_labels_use_route_numbers() -> None:
    """国道、省道只写 G/S 编号。江南大道、滨江路是城区路名，不能当成这两层的名字。"""
    payload = {
        "elements": [
            _named_way(1, {"highway": "trunk", "ref": "G347", "name": "江南大道"}, 105.956),
            _named_way(2, {"highway": "trunk", "ref": "G212", "name": "滨江路"}, 105.980),
            _named_way(3, {"highway": "primary", "ref": "S304", "name": "江南大道"}, 105.966),
            _named_way(4, {"highway": "trunk", "ref": "G212;S206", "name": "七里大道"}, 105.990),
            _named_way(5, {"highway": "secondary", "name": "滨江南路"}, 105.970),
        ]
    }
    bundle = parse_overpass_payload(payload)
    names = {(feature.category, feature.name) for feature in bundle.features}
    assert (ContextCategory.NATIONAL, "G347") in names
    assert (ContextCategory.NATIONAL, "G212") in names
    assert (ContextCategory.PROVINCIAL, "S304") in names
    shown = {feature.name for feature in bundle.features if feature.category in {ContextCategory.NATIONAL, ContextCategory.PROVINCIAL}}
    assert "江南大道" not in shown
    assert "滨江路" not in shown
    assert "七里大道" not in shown
    city = [feature for feature in bundle.features if feature.name == "滨江南路"]
    assert city and all(feature.category is ContextCategory.COUNTY for feature in city)


def test_route_relation_marks_untagged_member_as_national() -> None:
    """线路关系里的国道成员，即使路上没写 G 编号，也要画成国道。"""
    payload = {
        "elements": [
            {
                "type": "way",
                "id": 544199857,
                "tags": {"highway": "trunk"},
                "geometry": [
                    {"lon": 105.972, "lat": 31.569},
                    {"lon": 105.968, "lat": 31.568},
                ],
            },
            {
                "type": "relation",
                "id": 20295509,
                "tags": {"type": "route", "route": "road", "ref": "G347", "name": "347国道"},
                "members": [{"type": "way", "ref": 544199857, "role": ""}],
            },
        ]
    }
    bundle = parse_overpass_payload(payload)
    national = [feature for feature in bundle.features if feature.category is ContextCategory.NATIONAL]
    assert len(national) == 1
    assert national[0].name == "G347"
    assert national[0].id == "way/544199857"


def test_online_fetch_skips_cache_without_route_relations(tmp_path, monkeypatch) -> None:
    """旧缓存没有线路关系时，联网要重新查，不能继续用断开的国道。"""
    import json

    from fx.features.map.infrastructure.map_context import overpass

    cache_file = tmp_path / "old.json"
    cache_file.write_text(
        json.dumps(
            {
                "elements": [
                    {
                        "type": "way",
                        "id": 1,
                        "tags": {"highway": "trunk", "ref": "G347"},
                        "geometry": [
                            {"lon": 105.95, "lat": 31.56},
                            {"lon": 105.96, "lat": 31.56},
                        ],
                    }
                ]
            }
        ),
        encoding="utf-8",
    )
    monkeypatch.setattr(overpass, "_cache_path", lambda _bounds: cache_file)
    monkeypatch.setattr(overpass, "_read_covering_cache", lambda *_args, **_kwargs: None)
    asked: list[str] = []

    def _fail(query: str, **_kwargs):
        asked.append(query)
        return None

    monkeypatch.setattr(overpass, "_request_overpass", _fail)
    bundle = overpass.fetch_context((105.94, 31.55, 105.97, 31.57), allow_network=True)
    assert asked
    assert any(feature.name == "G347" for feature in bundle.features)
    offline = overpass.fetch_context((105.94, 31.55, 105.97, 31.57), allow_network=False)
    assert any(feature.name == "G347" for feature in offline.features)


def test_named_rivers_keep_only_the_main_stem() -> None:
    """多条有名长河并存时，河流层只留最长的主干，其余进溪流。"""
    payload = {
        "elements": [
            {
                "type": "way",
                "id": 1,
                "tags": {"waterway": "river", "name": "嘉陵江"},
                "geometry": [
                    {"lon": 105.840, "lat": 32.430},
                    {"lon": 105.940, "lat": 32.480},
                ],
            },
            {
                "type": "way",
                "id": 2,
                "tags": {"waterway": "river", "name": "东河"},
                "geometry": [
                    {"lon": 105.850, "lat": 32.435},
                    {"lon": 105.900, "lat": 32.455},
                ],
            },
        ]
    }
    bundle = refine_context_bundle(parse_overpass_payload(payload))
    rivers = [feature.name for feature in bundle.features if feature.category is ContextCategory.RIVER]
    streams = [feature.name for feature in bundle.features if feature.category is ContextCategory.STREAM]
    assert rivers == ["嘉陵江"]
    assert "东河" in streams


def test_county_roads_stay_off_construction_default() -> None:
    """施工图默认不画县道。"""
    assert "county" not in construction_visible_line_keys()
    assert "stream" not in construction_visible_line_keys()


def test_county_roads_near_project_line_are_kept(qapp) -> None:  # noqa: ARG001
    """勾选县道后，图幅里的县道都要画出来，不能只留贴着线路的一小段。"""
    context = ContextBundle(
        features=(
            ContextFeature(
                id="way/near",
                category=ContextCategory.COUNTY,
                parts=(MapPart(GeometryKind.LINE, ((105.841, 32.431), (105.850, 32.431))),),
                name="近线县道",
            ),
            ContextFeature(
                id="way/far",
                category=ContextCategory.COUNTY,
                parts=(MapPart(GeometryKind.LINE, ((105.841, 32.438), (105.850, 32.438))),),
                name="远处县道",
            ),
        ),
        bounds=(105.83, 32.42, 105.87, 32.45),
    )
    result = render_map_image(
        _document(),
        context,
        ExportOptions(
            width=800,
            height=600,
            basemap=None,
            bake_overlay=False,
            visible_line_keys=("route", "county"),
        ),
    )
    names = {line.label for line in result.facts.lines if line.key == "county"}
    assert "近线县道" in names
    assert "远处县道" in names


def test_highway_label_survives_overlap(qapp) -> None:  # noqa: ARG001
    """高等级路名挤在一起时要挪开或收起，成品上不能叠字。单独一条高速名仍要留下。"""
    crowded = SheetFacts(
        width=400,
        height=300,
        content=(20.0, 20.0, 360.0, 200.0),
        view=SheetView(0.0, 0.0, 1.0, 200.0, 120.0),
        lines=(
            SheetPolyline("highway", ((40.0, 80.0), (200.0, 80.0)), label="兰海高速", label_at=(120.0, 80.0)),
            SheetPolyline("national", ((40.0, 82.0), (200.0, 82.0)), label="G347", label_at=(120.0, 82.0)),
        ),
        places=(),
    )
    laid = layout_sheet_labels(crowded, "Microsoft YaHei")
    visible = [line for line in laid.lines if line.label and not line.hide_label]
    assert visible
    alone = layout_sheet_labels(
        SheetFacts(
            width=400,
            height=300,
            content=(20.0, 20.0, 360.0, 200.0),
            view=SheetView(0.0, 0.0, 1.0, 200.0, 120.0),
            lines=(
                SheetPolyline("highway", ((40.0, 80.0), (200.0, 80.0)), label="兰海高速", label_at=(120.0, 80.0)),
            ),
            places=(),
        ),
        "Microsoft YaHei",
    )
    assert any(line.label == "兰海高速" and not line.hide_label for line in alone.lines)


def test_sheet_bottom_band_is_tighter_but_keeps_margin() -> None:
    """下边留给说明和图例，预览里这两块不能互相压住。"""
    frame = sheet_frame(1600, 1200)
    assert frame.bottom >= 160
    assert frame.bottom > frame.content_height * 0.30
    assert frame.top >= 36
    assert frame.top < frame.content_height * 0.12


def test_legend_follows_draw_checkboxes() -> None:
    """关掉国道、县道后，图例里不再列出这两项。"""
    cells = legend_cells_for_sheet(
        LEGEND_CELLS,
        visible_line_keys=("route", "highway", "river"),
        visible_place_keys=("city", "town"),
        north_visible=True,
    )
    labels = [cell.label for cell in cells]
    assert "高速公路" in labels
    assert "河流" in labels
    assert "国道" not in labels
    assert "县道" not in labels


def test_export_legend_omits_hidden_layers(qapp) -> None:  # noqa: ARG001
    """成品图例只列当前画出的周边层。"""
    result = render_map_image(
        _document(),
        None,
        ExportOptions(
            width=800,
            height=600,
            basemap=None,
            visible_line_keys=("route", "highway"),
            visible_place_keys=("city",),
        ),
    )
    image = result.image.convertToFormat(QImage.Format.Format_RGB32)
    assert image.width() == 800
    labels = [
        cell.label
        for cell in legend_cells_for_sheet(
            LEGEND_CELLS,
            visible_line_keys=("route", "highway"),
            visible_place_keys=("city",),
            north_visible=True,
        )
    ]
    assert "高速公路" in labels
    assert "国道" not in labels


def test_existing_span_row_point_write_stays_fast() -> None:
    """档号行已经在时，写入坐标不能再整本重开大表。"""
    import time
    from io import BytesIO

    from fx.features.crossing_net.infrastructure.points_store import build_crossing_point_bytes

    wb = Workbook()
    ws = wb.active
    ws.title = "跨越封网"
    ws["A1"] = "档号"
    ws["B1"] = "左塔挂点X坐标"
    ws["C1"] = "左塔挂点Y坐标"
    ws["A2"] = "N159-N160"
    calc = wb.create_sheet("计算")
    for row in range(1, 400):
        for col in range(1, 8):
            calc.cell(row=row, column=col, value=row * col)
    payload = BytesIO()
    wb.save(payload)
    started = time.perf_counter()
    table, saved = build_crossing_point_bytes(
        payload.getvalue(),
        "date.xlsx",
        "N159-N160",
        CrossingPointKind.LEFT_TOWER,
        XY(855.786, 256.349),
        CrossingNetPrefs(),
    )
    elapsed = time.perf_counter() - started
    assert table.points[CrossingPointKind.LEFT_TOWER].x == 855.786
    assert elapsed < 2.0
    reloaded = load_workbook(BytesIO(saved))
    try:
        assert reloaded["跨越封网"]["B2"].value == 855.786
        assert reloaded["计算"]["G399"].value == 399 * 7
    finally:
        reloaded.close()


def test_map_export_overwrites_same_png_name(vfs: VirtualFsService) -> None:
    """同名环境图再次保存时覆盖旧文件，不另起一份。"""
    folder = vfs.create_folder(ROOT_NODE_ID, "出图")
    first = vfs.create_file(folder.id, "环境图.png", b"old")
    saved = vfs.write_file_resolving_name_conflict(
        folder.id,
        "环境图.png",
        b"new-bytes",
        conflict="overwrite",
    )
    assert saved is not None
    assert saved.id == first.id
    assert vfs.read_file_bytes(first.id) == b"new-bytes"


@pytest.mark.skipif(not is_available(), reason="cadcore 不可用")
def test_dwg_opens_in_app_preview(vfs: VirtualFsService) -> None:
    """单击 DWG 应进入软件内预览，而不是外部 CAD。"""
    node = vfs.create_file(ROOT_NODE_ID, "N159-N160.dwg", b"dwg")
    registry = build_default_special_tab_registry()
    ctx = TabOpenContext(
        node_id=node.id,
        node=node,
        vfs=vfs,
        host=None,  # type: ignore[arg-type]
    )
    provider = registry.resolve(ctx)
    assert provider is not None
    assert provider.__class__.__name__ == "DwgPreviewTabProvider"


@pytest.mark.skipif(not is_available(), reason="cadcore 不可用")
def test_queued_picks_keep_every_point(qapp, qtbot, vfs: VirtualFsService) -> None:
    """保存尚未完成时再拾一个点，两个坐标都要写进表，按钮也要先显示。"""
    from test_crossing_net_feedback import (
        _FeedbackHost,
        _close_dwg_tab,
        _scene_with_workbook,
        _wait_dwg_tab,
    )

    drawing_id, book_id = _scene_with_workbook(vfs, dxf_under_role=True)
    host = _FeedbackHost()
    tab = DwgPreviewTab(drawing_id, vfs, host)  # type: ignore[arg-type]
    tab.show()
    try:
        _wait_dwg_tab(qapp, tab)
        panel = tab._crossing_panel  # noqa: SLF001
        assert panel is not None
        panel._save_picked_point(_field(CrossingPointKind.LEFT_TOWER), XY(855.786, 256.349))  # noqa: SLF001
        panel._save_picked_point(_field(CrossingPointKind.CONTROL_A), XY(898.888, 220.283))  # noqa: SLF001
        button = panel._point_buttons[CrossingPointKind.CONTROL_A]  # noqa: SLF001
        assert "898.888" in button.text()
        def _both_points_saved() -> bool:
            if panel._save_worker is not None or panel._pending_saves:  # noqa: SLF001
                return False
            loaded = load_crossing_points(
                vfs,
                vfs.get(book_id),  # type: ignore[arg-type]
                "N159-N160",
                CrossingNetPrefs(),
            )
            left = loaded.points.get(CrossingPointKind.LEFT_TOWER)
            control = loaded.points.get(CrossingPointKind.CONTROL_A)
            return (
                left is not None
                and control is not None
                and left.x == pytest.approx(855.786)
                and control.x == pytest.approx(898.888)
            )

        qtbot.waitUntil(_both_points_saved, timeout=20_000)
        stored = panel._table.points  # noqa: SLF001
        assert stored[CrossingPointKind.LEFT_TOWER].x == pytest.approx(855.786)
        assert stored[CrossingPointKind.CONTROL_A].x == pytest.approx(898.888)
    finally:
        _close_dwg_tab(qapp, tab)
