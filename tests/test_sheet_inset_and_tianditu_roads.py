"""说明框和图例共用图边内边距，以及天地图道路分类。"""

from __future__ import annotations

from fx.features.map.application.dtos import ExportOptions
from fx.features.map.drawing.map_renderer import (
    NOTE_SIDE_GAP,
    _legend_geom,
    default_note_origin,
)
from fx.features.map.domain.context import ContextCategory
from fx.features.map.domain.sheet_edit import LEGEND_CELLS
from fx.features.map.infrastructure.map_context.tianditu import (
    classify_tianditu_road,
    features_from_tianditu_geojson,
    replace_major_roads,
)
from fx.features.map.infrastructure.map_context.model import ContextBundle, ContextFeature
from fx.features.map.infrastructure.ovital.model import GeometryKind, MapPart
from fx.features.map.presentation.dialogs.export_settings_dialog import MapExportSettingsPanel


def test_legend_default_inset_matches_note_gap(qapp) -> None:  # noqa: ARG001
    """图例默认离图边的距离要和说明框同一条缝。"""
    width, height = 1600, 1200
    geom = _legend_geom(width, LEGEND_CELLS)
    legend_left = width - geom.box_width - geom.margin
    legend_bottom = height - geom.box_height - geom.margin
    note = default_note_origin(width, height, "工程简要说明", "正文", "Microsoft YaHei")
    assert geom.margin == NOTE_SIDE_GAP
    assert legend_left == width - geom.box_width - NOTE_SIDE_GAP
    assert legend_bottom == height - geom.box_height - NOTE_SIDE_GAP
    assert note.x() >= NOTE_SIDE_GAP
    assert note.y() >= NOTE_SIDE_GAP


def test_sheet_inset_moves_legend_and_note_together(qapp) -> None:  # noqa: ARG001
    """加大内边距后，图例和说明都往图里收。"""
    width, height = 1600, 1200
    inset = 48.0
    geom = _legend_geom(width, LEGEND_CELLS, inset=inset)
    note = default_note_origin(
        width,
        height,
        "工程简要说明",
        "正文",
        "Microsoft YaHei",
        inset=inset,
    )
    assert geom.margin == inset
    assert width - (width - geom.box_width - geom.margin) - geom.box_width == inset
    assert note.x() >= inset
    options = ExportOptions(sheet_inset=inset)
    assert options.sheet_inset == inset


def test_settings_panel_exposes_shared_inset_and_road_source(qapp) -> None:  # noqa: ARG001
    """出图参数里能调统一内边距，也能选道路来源。"""
    panel = MapExportSettingsPanel(default_title="线路")
    settings = panel.settings()
    assert settings.sheet_inset == NOTE_SIDE_GAP
    assert settings.road_source == "osm"
    panel.set_sheet_inset(40)
    panel.set_road_source("tianditu")
    changed = panel.settings()
    assert changed.sheet_inset == 40
    assert changed.road_source == "tianditu"
    options = changed.to_options()
    assert options.sheet_inset == 40
    assert options.road_source == "tianditu"


def test_classify_tianditu_major_roads() -> None:
    """天地图公路按技术等级和编号分成高速、国道、省道。"""
    assert classify_tianditu_road({"RN": "G75", "NAME": "兰州-海口高速公路", "RTEG": "高", "GB": 420101}) is ContextCategory.HIGHWAY
    assert classify_tianditu_road({"RN": "S2", "NAME": "成都-巴中高速公路", "RTEG": "高", "GB": 420201}) is ContextCategory.HIGHWAY
    assert classify_tianditu_road({"RN": "G212", "NAME": "兰州-重庆", "RTEG": "一", "GB": 420101}) is ContextCategory.NATIONAL
    assert classify_tianditu_road({"RN": "S101", "NAME": "成都-南江", "RTEG": "二", "GB": 420201}) is ContextCategory.PROVINCIAL
    assert classify_tianditu_road({"RN": "XR01", "NAME": "潆溪-盘龙", "RTEG": "三", "GB": 420301}) is None


def test_tianditu_geojson_becomes_major_road_features() -> None:
    """WFS 返回的线要素只收高速、国道、省道。"""
    payload = {
        "type": "FeatureCollection",
        "features": [
            {
                "type": "Feature",
                "id": "LRDL.1",
                "geometry": {"type": "LineString", "coordinates": [[105.9, 31.5], [105.91, 31.51]]},
                "properties": {"RN": "G212", "NAME": "兰州-重庆", "RTEG": "一", "GB": 420101, "OBJECTID": 1},
            },
            {
                "type": "Feature",
                "id": "LRDL.2",
                "geometry": {"type": "LineString", "coordinates": [[105.92, 31.52], [105.93, 31.53]]},
                "properties": {"RN": "XR01", "NAME": "县道", "RTEG": "三", "GB": 420301, "OBJECTID": 2},
            },
        ],
    }
    features = features_from_tianditu_geojson(payload)
    assert len(features) == 1
    assert features[0].category is ContextCategory.NATIONAL
    assert features[0].name == "G212"
    assert features[0].parts[0].kind is GeometryKind.LINE


def test_replace_major_roads_keeps_rivers_and_villages() -> None:
    """换成天地图道路时，河流和村庄仍用原来的周边结果。"""
    river = ContextFeature(
        id="river-1",
        category=ContextCategory.RIVER,
        parts=(MapPart(GeometryKind.LINE, ((105.9, 31.5), (105.91, 31.51))),),
        name="嘉陵江",
    )
    osm_road = ContextFeature(
        id="way/1",
        category=ContextCategory.NATIONAL,
        parts=(MapPart(GeometryKind.LINE, ((105.9, 31.5), (105.92, 31.52))),),
        name="G212",
    )
    tianditu_road = ContextFeature(
        id="tdt/LRDL.1",
        category=ContextCategory.NATIONAL,
        parts=(MapPart(GeometryKind.LINE, ((105.9, 31.5), (105.93, 31.53))),),
        name="G212",
    )
    bundle = ContextBundle(features=(river, osm_road), bounds=(105.8, 31.1, 106.1, 31.9), attribution="osm")
    replaced = replace_major_roads(bundle, (tianditu_road,), attribution_note="道路来自天地图")
    ids = {feature.id for feature in replaced.features}
    assert "river-1" in ids
    assert "tdt/LRDL.1" in ids
    assert "way/1" not in ids
    assert "天地图" in replaced.attribution
