"""名称显隐：父子勾选、旧偏好迁移，以及导出时名字能单独关掉。"""

from __future__ import annotations

from fx.features.map.infrastructure.map_context.model import ContextBundle, ContextCategory, ContextFeature
from fx.features.map.infrastructure.map_export import ExportOptions, render_map_image
from fx.features.map.infrastructure.map_export.name_visibility import (
    KEY_MASTER,
    KEY_TOWERS,
    NameVisibility,
    construction_hidden_name_keys,
    feature_name_keys,
    line_name_key,
    migrated_hidden_name_keys,
    place_name_key,
    project_feature_key,
)
from fx.features.map.infrastructure.ovital.model import GeometryKind, MapDocument, MapFeature, MapPart, SourceCrs


def _point(feature_id: str, name: str, folder: str = "工程 / 塔位") -> MapFeature:
    return MapFeature(
        id=feature_id,
        name=name,
        folder=folder,
        parts=(MapPart(GeometryKind.POINT, ((105.84, 32.43),)),),
    )


def _line() -> MapFeature:
    return MapFeature(
        id="line-1",
        name="N159",
        folder="工程 / 线路",
        parts=(MapPart(GeometryKind.LINE, ((105.84, 32.43), (105.86, 32.44))),),
    )


def test_parent_hide_blocks_child_name() -> None:
    """父级关掉后，子级即使没单独关也不画名字。"""
    feature = _point("p1", "N1")
    visibility = NameVisibility((KEY_TOWERS,))
    assert visibility.feature_name_visible(feature) is False
    assert visibility.feature_name_visible(_line()) is True


def test_reveal_child_also_opens_ancestors() -> None:
    """点开一个名字时，挡住它的父级也要打开。"""
    hidden = NameVisibility((KEY_MASTER, KEY_TOWERS, project_feature_key("p1")))
    opened = hidden.reveal((KEY_MASTER, KEY_TOWERS, project_feature_key("p1"), "project"))
    feature = _point("p1", "N1")
    assert opened.feature_name_visible(feature) is True
    assert set(feature_name_keys(feature)) <= {
        KEY_MASTER,
        "project",
        "folder:工程",
        "folder:工程 / 塔位",
        project_feature_key("p1"),
        KEY_TOWERS,
    }


def test_old_show_labels_false_hides_line_names() -> None:
    """旧配置关掉「显示线路名称」时，线路名进隐藏键，地名不跟着关。"""
    hidden = migrated_hidden_name_keys((), show_labels=False)
    visibility = NameVisibility(hidden)
    assert visibility.line_name_visible("river") is False
    assert visibility.place_name_visible("city") is True
    assert migrated_hidden_name_keys(("towers",), show_labels=False) == ("towers",)


def test_construction_preset_hides_tower_and_village_names() -> None:
    """施工平面图默认不写塔号、村庄名、设施名和乡村路名。"""
    visibility = NameVisibility(construction_hidden_name_keys())
    assert visibility.feature_name_visible(_point("p1", "N1")) is False
    assert visibility.place_name_visible("village") is False
    assert visibility.place_name_visible("city") is True
    assert visibility.line_name_visible("highway") is True
    assert visibility.line_name_visible("track") is False
    assert visibility.visible("pins") is False


def test_renderer_keeps_place_mark_when_name_hidden(qapp) -> None:  # noqa: ARG001
    """关掉地名名称后，符号还在，名字不写进成品。"""
    document = MapDocument(
        name="sample",
        source_format="ovkml",
        coordinate_note="",
        features=(_line(),),
        source_crs=SourceCrs.WGS84,
    )
    place = ContextFeature(
        id="node/1",
        category=ContextCategory.TOWN,
        parts=(MapPart(GeometryKind.POINT, ((105.85, 32.435),)),),
        name="宝轮镇",
        place="town",
    )
    shown = render_map_image(
        document,
        ContextBundle(features=(place,)),
        ExportOptions(width=640, height=480, basemap=None, bake_overlay=True, show_scale_bar=False),
    )
    hidden = render_map_image(
        document,
        ContextBundle(features=(place,)),
        ExportOptions(
            width=640,
            height=480,
            basemap=None,
            bake_overlay=True,
            show_scale_bar=False,
            hidden_name_keys=(place_name_key("town"),),
        ),
    )
    assert shown.facts is not None and hidden.facts is not None
    assert shown.facts.places[0].name == "宝轮镇"
    assert hidden.facts.places[0].name == "宝轮镇"
    assert hidden.facts.places[0].level == "town"
    assert shown.image.isNull() is False
    assert hidden.image.isNull() is False


def test_hidden_river_name_stays_in_facts_for_preview(qapp) -> None:  # noqa: ARG001
    """预览事实仍带着名称，画布再按隐藏键决定写不写，避免为改名字重画底图。"""
    document = MapDocument(
        name="sample",
        source_format="ovkml",
        coordinate_note="",
        features=(_line(),),
        source_crs=SourceCrs.WGS84,
    )
    river = ContextFeature(
        id="way/1",
        category=ContextCategory.RIVER,
        parts=(MapPart(GeometryKind.LINE, ((105.84, 32.43), (105.86, 32.44))),),
        name="嘉陵江",
    )
    result = render_map_image(
        document,
        ContextBundle(features=(river,)),
        ExportOptions(
            width=640,
            height=480,
            basemap=None,
            bake_overlay=False,
            show_scale_bar=False,
            hidden_name_keys=(line_name_key("river"),),
        ),
    )
    assert result.facts is not None
    assert any(line.label == "嘉陵江" for line in result.facts.lines)


def test_hidden_project_feature_name_keeps_geometry_and_source_id(qapp) -> None:  # noqa: ARG001
    """关掉一条项目线路的名字时，事实仍带着名字和要素 id，成品再按隐藏键决定写不写。"""
    document = MapDocument(
        name="sample",
        source_format="ovkml",
        coordinate_note="",
        features=(_line(),),
        source_crs=SourceCrs.WGS84,
    )
    shown = render_map_image(
        document,
        None,
        ExportOptions(width=640, height=480, basemap=None, bake_overlay=True, show_scale_bar=False),
    )
    hidden = render_map_image(
        document,
        None,
        ExportOptions(
            width=640,
            height=480,
            basemap=None,
            bake_overlay=True,
            show_scale_bar=False,
            hidden_name_keys=(project_feature_key("line-1"),),
        ),
    )
    assert shown.facts is not None and hidden.facts is not None
    labeled = next(line for line in shown.facts.lines if line.label == "N159")
    assert labeled.source_id == "line-1"
    hidden_line = next(line for line in hidden.facts.lines if line.label == "N159")
    assert hidden_line.source_id == "line-1"
    shown_bytes = bytes(shown.image.constBits())
    hidden_bytes = bytes(hidden.image.constBits())
    assert shown_bytes != hidden_bytes


def test_replacing_legend_keeps_hidden_lines_and_shows_new_ones(qapp) -> None:
    """换图例表时，原来关掉的线条继续关着，新加的线条默认画出。"""
    from fx.features.map.infrastructure.map_export.sheet_edit import LEGEND_CELLS, LegendCell
    from fx.features.map.presentation.sheet_session import MapSheetSession

    session = MapSheetSession("legend-visibility", load_prefs=False)
    session.toggle_line("kv", False)
    cells = [cell for cell in LEGEND_CELLS if cell.style_key != "railway"]
    cells.append(LegendCell("line", "检修便道", "line", "access", "#333333", 1.5))
    session.replace_cells(cells)
    assert "kv" not in session.visible_line_keys
    assert "railway" not in session.visible_line_keys
    assert "access" in session.visible_line_keys
    session.deleteLater()


def test_session_sheet_prefs_keep_form_and_follow_session(qapp) -> None:
    """地图页改显隐后，偏好里的图例字段跟会话走，出图表单仍保持上次的值。"""
    from fx.features.map.presentation.export_prefs import (
        MapExportPreviewPrefs,
        load_map_export_preview_prefs,
        save_map_export_preview_prefs,
    )
    from fx.features.map.presentation.sheet_session import MapSheetSession, persist_session_sheet

    save_map_export_preview_prefs(MapExportPreviewPrefs(width=1800, height=1200, basemap_key="esri"))
    session = MapSheetSession("persist-sheet", load_prefs=False)
    session.toggle_line("kv", False)
    session.set_line_style("route", "#112233", 3.5)
    session.set_hidden_name_keys(("towers",))
    persist_session_sheet(session)
    saved = load_map_export_preview_prefs()
    assert saved is not None
    assert saved.width == 1800
    assert saved.basemap_key == "esri"
    assert "kv" not in saved.visible_line_keys
    assert saved.line_styles == (("route", "#112233", 3.5),)
    assert saved.hidden_name_keys == ("towers",)
    session.deleteLater()
