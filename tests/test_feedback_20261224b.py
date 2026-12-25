"""24 日下午反馈：分级、路名、图幅、设施名、点位写回和覆盖缓存。"""

from __future__ import annotations

from pathlib import Path

import pytest
from PySide6.QtCore import QRectF
from PySide6.QtGui import QFont, QFontMetrics

from fx.features.crossing_net.domain.crossing_net import CrossingNetPrefs, CrossingPointKind, XY
from fx.features.crossing_net.infrastructure.points_store import build_crossing_point_bytes, save_crossing_point
from fx.features.map.infrastructure.map_context.model import ContextBundle, ContextCategory, ContextFeature
from fx.features.map.infrastructure.map_context.overpass import _category_of, refine_context_bundle
from fx.features.map.infrastructure.map_export import ExportOptions, render_map_image
from fx.features.map.infrastructure.map_export.name_visibility import (
    KEY_PINS,
    construction_hidden_name_keys,
    line_name_key,
)
from fx.features.map.infrastructure.map_export.renderer import (
    NOTE_SIDE_GAP,
    default_title_origin,
    layout_sheet_labels,
    sheet_frame,
)
from fx.features.map.infrastructure.map_export.sheet_edit import SheetFacts, SheetPolyline, SheetView
from fx.features.map.infrastructure.ovital import GeometryKind, MapDocument, MapFeature, MapPart, SourceCrs
from fx.core.vfs.service import ROOT_NODE_ID
from fx.features.map.presentation.widgets.sheet_preview_canvas import ExportPreviewCanvas


_DATE_XLSX = Path(
    r"F:\ai20260401\fx\.fx\workspaces\4c1089b5-fc77-4ba2-af20-9502a44bedc5"
    r"\data\blobs\9594591b-41dc-4d90-8f7b-e24e3960ea44"
)


def _document() -> MapDocument:
    """一条东西向线路，用来给出图范围。"""
    line = MapFeature(
        id="line",
        name="N159-N160",
        folder="线路",
        parts=(MapPart(GeometryKind.LINE, ((105.840, 32.430), (105.860, 32.430))),),
    )
    return MapDocument(
        name="广元",
        source_format="ovkml",
        coordinate_note="",
        features=(line,),
        source_crs=SourceCrs.WGS84,
    )


def test_unnumbered_trunk_is_not_highway() -> None:
    """没有高速编号的快速路、城区大道不能进高速公路层。"""
    assert (
        _category_of({"type": "way", "tags": {"highway": "trunk", "name": "张飞南路"}})
        is not ContextCategory.HIGHWAY
    )
    assert (
        _category_of({"type": "way", "tags": {"highway": "trunk_link"}})
        is not ContextCategory.HIGHWAY
    )
    assert (
        _category_of({"type": "way", "tags": {"highway": "motorway", "ref": "G75", "name": "兰海高速"}})
        is ContextCategory.HIGHWAY
    )


def test_county_roads_are_not_dropped_for_being_far_from_the_line(qapp) -> None:  # noqa: ARG001
    """勾选县道后应画出范围内的县道，不能只留项目线旁边的一小段。"""
    far = ContextFeature(
        id="way/county-far",
        category=ContextCategory.COUNTY,
        parts=(MapPart(GeometryKind.LINE, ((105.900, 32.480), (105.910, 32.490))),),
        name="Y045",
    )
    near = ContextFeature(
        id="way/county-near",
        category=ContextCategory.COUNTY,
        parts=(MapPart(GeometryKind.LINE, ((105.841, 32.431), (105.850, 32.431))),),
        name="Y062",
    )
    result = render_map_image(
        _document(),
        ContextBundle(features=(far, near)),
        ExportOptions(
            width=800,
            height=600,
            basemap=None,
            visible_line_keys=("route", "county"),
            sheet_chrome=False,
        ),
    )
    labels = {line.label for line in result.facts.lines if line.key == "county"}
    assert "Y045" in labels
    assert "Y062" in labels


def test_unnamed_highway_pieces_join_into_one_line() -> None:
    """高速公路碎段即使暂时没有名称，端点相接也要拼成一条，不能画成一串点。"""
    pieces = (
        ContextFeature(
            id="way/h1",
            category=ContextCategory.HIGHWAY,
            parts=(MapPart(GeometryKind.LINE, ((105.840, 32.430), (105.850, 32.430))),),
            name="",
        ),
        ContextFeature(
            id="way/h2",
            category=ContextCategory.HIGHWAY,
            parts=(MapPart(GeometryKind.LINE, ((105.850, 32.430), (105.860, 32.430))),),
            name="",
        ),
        ContextFeature(
            id="way/h3",
            category=ContextCategory.HIGHWAY,
            parts=(MapPart(GeometryKind.LINE, ((105.860, 32.430), (105.870, 32.431))),),
            name="兰海高速",
        ),
    )
    refined = refine_context_bundle(ContextBundle(features=pieces))
    highways = [feature for feature in refined.features if feature.category is ContextCategory.HIGHWAY]
    assert len(highways) == 1
    assert highways[0].name == "兰海高速"
    assert len(highways[0].parts[0].vertices) >= 4


def test_unnamed_highway_ramp_attaches_to_named_mainline() -> None:
    """贴在主线中段的无名匝道丢掉，避免高速路上冒出小支点。"""
    main = ContextFeature(
        id="way/main",
        category=ContextCategory.HIGHWAY,
        parts=(
            MapPart(
                GeometryKind.LINE,
                ((105.840, 32.430), (105.850, 32.430), (105.860, 32.430)),
            ),
        ),
        name="兰海高速",
    )
    ramp = ContextFeature(
        id="way/ramp",
        category=ContextCategory.HIGHWAY,
        parts=(MapPart(GeometryKind.LINE, ((105.850, 32.430), (105.850, 32.436))),),
        name="",
    )
    refined = refine_context_bundle(ContextBundle(features=(main, ramp)))
    highways = [feature for feature in refined.features if feature.category is ContextCategory.HIGHWAY]
    assert len(highways) == 1
    assert highways[0].name == "兰海高速"
    vertices = [vertex for part in highways[0].parts for vertex in part.vertices]
    assert (105.850, 32.436) not in vertices


def test_joined_highway_keeps_name_when_one_piece_is_tunnel() -> None:
    """主线里夹着隧道段时，整条高速仍要保留名称。"""
    open_road = ContextFeature(
        id="way/open",
        category=ContextCategory.HIGHWAY,
        parts=(MapPart(GeometryKind.LINE, ((105.840, 32.430), (105.850, 32.430))),),
        name="兰海高速",
    )
    tunnel = ContextFeature(
        id="way/tunnel",
        category=ContextCategory.HIGHWAY,
        parts=(MapPart(GeometryKind.LINE, ((105.850, 32.430), (105.860, 32.430))),),
        name="兰海高速",
        tunnel=True,
    )
    refined = refine_context_bundle(ContextBundle(features=(open_road, tunnel)))
    highways = [feature for feature in refined.features if feature.category is ContextCategory.HIGHWAY]
    assert len(highways) == 1
    assert highways[0].name == "兰海高速"
    assert highways[0].tunnel is False


def test_overlapping_national_labels_do_not_stack(qapp) -> None:  # noqa: ARG001
    """国道名称挤在一起时要挪开或收起，不能叠成一团。"""
    facts = SheetFacts(
        width=400,
        height=240,
        content=(20.0, 20.0, 360.0, 200.0),
        view=SheetView(0.0, 0.0, 1.0, 200.0, 120.0),
        lines=(
            SheetPolyline("national", ((40.0, 80.0), (200.0, 80.0)), label="G347", label_at=(120.0, 80.0)),
            SheetPolyline(
                "national",
                ((40.0, 82.0), (200.0, 82.0)),
                label="保宁醋西路",
                label_at=(122.0, 81.0),
            ),
            SheetPolyline(
                "national",
                ((40.0, 84.0), (200.0, 84.0)),
                label="张飞南路",
                label_at=(121.0, 83.0),
            ),
        ),
        places=(),
    )
    laid = layout_sheet_labels(facts, "Microsoft YaHei")
    font = QFont("Microsoft YaHei")
    font.setPixelSize(14)
    metrics = QFontMetrics(font)
    boxes: list[QRectF] = []
    for line in laid.lines:
        if line.hide_label or not line.label or line.label_at is None:
            continue
        width = float(metrics.horizontalAdvance(line.label))
        height = float(metrics.height())
        boxes.append(
            QRectF(
                line.label_at[0] - width - 6.0,
                line.label_at[1] - height * 0.35,
                width,
                height,
            )
        )
    for index, box in enumerate(boxes):
        for other in boxes[index + 1 :]:
            assert not box.intersects(other)


def _visible_line_labels(facts: SheetFacts) -> list[str]:
    """当前仍画出来的线路名。"""
    return [line.label for line in facts.lines if line.label and not line.hide_label]


def _national_cluster(gap: float) -> SheetFacts:
    """同一批国道名，按给定像素间距排开。间距大相当于图面放大。"""
    names = ("G347", "保宁醋西路", "张飞南路", "书院路", "汉城路", "七里大道")
    lines = tuple(
        SheetPolyline(
            "national",
            ((40.0, 70.0 + index * gap), (220.0, 70.0 + index * gap)),
            label=name,
            label_at=(130.0, 70.0 + index * gap),
        )
        for index, name in enumerate(names)
    )
    return SheetFacts(
        width=400,
        height=320,
        content=(20.0, 20.0, 360.0, 280.0),
        view=SheetView(0.0, 0.0, 1.0, 200.0, 160.0),
        lines=lines,
        places=(),
    )


def test_crowded_road_names_hide_until_zoomed_in(qapp) -> None:  # noqa: ARG001
    """名称挤在一起时按常识收起；同样这些路放大到间距够了再显示。"""
    crowded = layout_sheet_labels(_national_cluster(4.0), "Microsoft YaHei")
    zoomed = layout_sheet_labels(_national_cluster(42.0), "Microsoft YaHei")
    crowded_visible = _visible_line_labels(crowded)
    zoomed_visible = _visible_line_labels(zoomed)
    assert crowded_visible
    assert len(crowded_visible) < len(zoomed_visible)
    assert "G347" in crowded_visible
    font = QFont("Microsoft YaHei")
    font.setPixelSize(14)
    metrics = QFontMetrics(font)
    boxes: list[QRectF] = []
    for line in crowded.lines:
        if line.hide_label or not line.label or line.label_at is None:
            continue
        width = float(metrics.horizontalAdvance(line.label))
        height = float(metrics.height())
        boxes.append(
            QRectF(
                line.label_at[0] - width - 6.0,
                line.label_at[1] - height * 0.35,
                width,
                height,
            )
        )
    for index, box in enumerate(boxes):
        padded = box.adjusted(-8.0, -8.0, 8.0, 8.0)
        for other in boxes[index + 1 :]:
            assert not padded.intersects(other)


def test_numbered_road_name_wins_over_street_name(qapp) -> None:  # noqa: ARG001
    """同一处只能留一个名字时，留下 G347 这类编号，收起街道名。"""
    facts = SheetFacts(
        width=400,
        height=240,
        content=(20.0, 20.0, 360.0, 200.0),
        view=SheetView(0.0, 0.0, 1.0, 200.0, 120.0),
        lines=(
            SheetPolyline(
                "national",
                ((40.0, 80.0), (200.0, 80.0)),
                label="保宁醋西路",
                label_at=(120.0, 80.0),
            ),
            SheetPolyline("national", ((40.0, 82.0), (200.0, 82.0)), label="G347", label_at=(122.0, 81.0)),
        ),
        places=(),
    )
    visible = _visible_line_labels(layout_sheet_labels(facts, "Microsoft YaHei"))
    assert "G347" in visible
    assert "保宁醋西路" not in visible


def test_hidden_county_name_does_not_crowd_out_national_name(qapp) -> None:  # noqa: ARG001
    """没画出来的县道名不能占位置，否则国道名会被看不见的字挤掉。"""
    national = ContextFeature(
        id="way/g212",
        category=ContextCategory.NATIONAL,
        parts=(MapPart(GeometryKind.LINE, ((105.8420, 32.4315), (105.8580, 32.4315))),),
        name="汉城路",
    )
    county = ContextFeature(
        id="way/county",
        category=ContextCategory.COUNTY,
        parts=(MapPart(GeometryKind.LINE, ((105.8420, 32.4315), (105.8580, 32.4315))),),
        name="汉城路",
    )
    result = render_map_image(
        _document(),
        ContextBundle(features=(national, county)),
        ExportOptions(
            width=640,
            height=480,
            basemap=None,
            bake_overlay=False,
            show_scale_bar=False,
            visible_line_keys=("route", "national"),
        ),
    )
    assert result.facts is not None
    visible = [
        line.label
        for line in result.facts.lines
        if line.key == "national" and line.label and not line.hide_label
    ]
    assert "汉城路" in visible


def test_construction_sheet_hides_pin_and_track_names() -> None:
    """施工图默认不写设施名和乡村路名，避免图面铺满文字。"""
    hidden = construction_hidden_name_keys()
    assert KEY_PINS in hidden
    assert line_name_key("track") in hidden


def test_title_keeps_gap_from_top_frame(qapp) -> None:  # noqa: ARG001
    """图名与上边框之间要留出空隙，不能贴边。"""
    origin = default_title_origin(1600, 1200, "广元110500千伏输变电工程", "Microsoft YaHei")
    frame = sheet_frame(1600, 1200)
    assert origin.y() >= 12.0
    assert frame.top - origin.y() >= 16.0


def test_preview_note_does_not_cover_legend(qapp) -> None:  # noqa: ARG001
    """预览里说明不能压到图例上，保存前后位置关系要一致。"""
    canvas = ExportPreviewCanvas()
    canvas.resize(960, 720)
    result = render_map_image(
        _document(),
        None,
        ExportOptions(
            width=960,
            height=720,
            basemap=None,
            title="广元110500千伏输变电工程",
            note_heading="工程简要说明",
            note_body="啥的萨达撒萨达萨达撒撒大声地洒水大的撒大萨达" * 10,
            show_legend=True,
        ),
    )
    canvas.set_sheet(result.image, "", result.facts)
    canvas.apply_chrome(
        title="广元110500千伏输变电工程",
        note_heading="工程简要说明",
        note_body="啥的萨达撒萨达萨达撒撒大声地洒水大的撒大萨达" * 10,
        show_legend=True,
    )
    note = canvas._note_item  # noqa: SLF001
    legend = canvas._legend  # noqa: SLF001
    note_right = note.pos().x() + note.content_width()
    assert note_right + NOTE_SIDE_GAP <= legend.pos().x() + 0.5
    canvas.close()


def test_covering_cache_prefers_the_smallest_cover(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """覆盖缓存应选刚好盖住当前范围的那份，并裁掉范围外的要素。"""
    from fx.features.map.infrastructure.map_context import overpass

    cache_dir = tmp_path / "map-context"
    cache_dir.mkdir()
    monkeypatch.setattr(overpass, "get_app_data_dir", lambda: tmp_path)

    def _payload(bounds: tuple[float, float, float, float], lon: float) -> dict:
        west, south, east, north = bounds
        return {
            "fx_bounds": [west, south, east, north],
            "elements": [
                {
                    "type": "way",
                    "id": int(lon * 1000),
                    "tags": {"highway": "motorway", "name": "兰海高速", "ref": "G75"},
                    "geometry": [
                        {"lon": lon, "lat": 32.44},
                        {"lon": lon + 0.01, "lat": 32.44},
                    ],
                }
            ],
        }

    small = cache_dir / "small.json"
    large = cache_dir / "large.json"
    small.write_text(__import__("json").dumps(_payload((105.80, 32.40, 105.90, 32.50), 105.84)), encoding="utf-8")
    large.write_text(__import__("json").dumps(_payload((105.70, 32.30, 106.10, 32.70), 106.00)), encoding="utf-8")
    bundle = overpass.fetch_context((105.82, 32.42, 105.88, 32.48), allow_network=False)
    names_lons = [feature.parts[0].vertices[0][0] for feature in bundle.features]
    assert names_lons
    assert all(lon < 105.95 for lon in names_lons)


def test_old_covering_cache_still_hits_when_viewport_slightly_exceeds_envelope(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """旧缓存没有查询盒时，视口比要素外包大几百米也要能用，不能整层变空。"""
    from fx.features.map.infrastructure.map_context import overpass

    cache_dir = tmp_path / "map-context"
    cache_dir.mkdir()
    monkeypatch.setattr(overpass, "get_app_data_dir", lambda: tmp_path)
    payload = {
        "elements": [
            {
                "type": "way",
                "id": 75,
                "tags": {"highway": "motorway", "name": "兰海高速", "ref": "G75"},
                "geometry": [
                    {"lon": 105.84, "lat": 32.435},
                    {"lon": 105.85, "lat": 32.445},
                ],
            }
        ]
    }
    (cache_dir / "old.json").write_text(__import__("json").dumps(payload), encoding="utf-8")
    bundle = overpass.fetch_context((105.83, 32.43, 105.86, 32.45), allow_network=False)
    assert any(feature.name == "兰海高速" for feature in bundle.features)


def test_saved_crossing_point_is_readable_from_vfs(vfs_fixture) -> None:
    """点位写入工作区后，再读同一份文件必须看到新坐标。"""
    if not _DATE_XLSX.is_file():
        pytest.skip("没有 date.xlsx 样本")
    vfs, _session, _root = vfs_fixture
    node = vfs.create_file(ROOT_NODE_ID, "date.xlsx", _DATE_XLSX.read_bytes())
    table = save_crossing_point(
        vfs,
        node,
        "N159-N160",
        CrossingPointKind.LEFT_NET_ANCHOR,
        XY(869.447, 201.004),
        CrossingNetPrefs(),
    )
    assert table.points[CrossingPointKind.LEFT_NET_ANCHOR] == XY(869.447, 201.004)
    reread = vfs.read_file_bytes(node.id)
    rebuilt, _saved = build_crossing_point_bytes(
        reread,
        "date.xlsx",
        "N159-N160",
        CrossingPointKind.RIGHT_NET_ANCHOR,
        XY(923.094, 202.268),
        CrossingNetPrefs(),
    )
    assert rebuilt.points[CrossingPointKind.LEFT_NET_ANCHOR].x == pytest.approx(869.447)
