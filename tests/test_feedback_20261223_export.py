"""23 日第三段出图反馈：符号同步、周边缓存、成品图标、说明与图例间隙。"""

from __future__ import annotations

import json
from pathlib import Path

from PySide6.QtCore import QRectF
from PySide6.QtGui import QColor, QImage, QPainter

from fx.features.map.infrastructure.map_annotations.model import AnnotationDocument, PinAnnotation, SymbolDefinition
from fx.features.map.infrastructure.map_annotations.symbols import SymbolLibrary
from fx.features.map.infrastructure.map_context.overpass import fetch_context
from fx.features.map.infrastructure.map_export import ExportOptions, render_map_image
from fx.features.map.infrastructure.map_export.renderer import default_note_origin
from fx.features.map.infrastructure.map_export.sheet_edit import LEGEND_CELLS, legend_cells_for_sheet
from fx.features.map.infrastructure.ovital import GeometryKind, MapDocument, MapFeature, MapPart, SourceCrs
from fx.features.map.drawing.annotation_painter import icon_geometry, paint_pins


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


def test_missing_custom_icon_keeps_builtin_forklift(qapp, tmp_path: Path) -> None:  # noqa: ARG001
    """自定义图片读不出来时，材料站仍用叉车，不能退成圆点。"""
    library = SymbolLibrary(tmp_path / "symbols")
    missing = tmp_path / "missing.png"
    library.apply_legend_symbol("material", label="中心材料站", image_path=str(missing))
    symbol = library.fallback("material")
    assert symbol.icon == "forklift"
    parts = icon_geometry(symbol.icon, QRectF(0, 0, 22, 22), QColor(symbol.color))
    assert len(parts) > 1


def test_export_material_pin_matches_legend_forklift(qapp, tmp_path: Path) -> None:  # noqa: ARG001
    """成品图上的材料站必须和图例一样是叉车，不能只剩黄点。"""
    library = SymbolLibrary(tmp_path / "symbols")
    missing = tmp_path / "gone.png"
    library.apply_legend_symbol("material", label="中心材料站", image_path=str(missing))
    annotations = AnnotationDocument(
        pins=[
            PinAnnotation(
                id="m1",
                symbol_key="material",
                lon=105.850,
                lat=32.430,
                label="中心材料站",
            )
        ]
    )
    result = render_map_image(
        _document(),
        None,
        ExportOptions(
            width=800,
            height=600,
            basemap=None,
            annotations=annotations,
            symbols=library,
            show_legend=True,
            show_scale_bar=False,
            bake_annotation_pins=True,
        ),
    )
    image = result.image.convertToFormat(QImage.Format.Format_RGB32)
    builtin = render_map_image(
        _document(),
        None,
        ExportOptions(
            width=800,
            height=600,
            basemap=None,
            annotations=annotations,
            symbols=SymbolLibrary(tmp_path / "builtin-symbols"),
            show_legend=True,
            show_scale_bar=False,
            bake_annotation_pins=True,
        ),
    )
    assert image == builtin.image.convertToFormat(QImage.Format.Format_RGB32)


def test_paint_pins_falls_back_when_custom_image_missing(qapp, tmp_path: Path) -> None:  # noqa: ARG001
    """画布图钉在自定义图丢失时，也要退回内置叉车。"""
    image = QImage(80, 80, QImage.Format.Format_RGB32)
    image.fill(QColor("#ffffff"))
    painter = QPainter(image)
    pin = PinAnnotation(id="m1", symbol_key="material", lon=0.0, lat=0.0, label="")
    symbol = SymbolDefinition(
        key="material",
        label="中心材料站",
        color="#F9A825",
        icon="custom",
        image_path=str(tmp_path / "nope.png"),
        size_px=36,
    )
    paint_pins(
        painter,
        [pin],
        lambda _key: symbol,
        lambda _lon, _lat: image.rect().center(),
        scale_hint=1.0,
    )
    painter.end()
    expected = QImage(80, 80, QImage.Format.Format_RGB32)
    expected.fill(QColor("#ffffff"))
    painter = QPainter(expected)
    paint_pins(
        painter,
        [pin],
        lambda _key: SymbolDefinition(
            key="material",
            label="中心材料站",
            color="#F9A825",
            icon="forklift",
            size_px=36,
        ),
        lambda _lon, _lat: expected.rect().center(),
        scale_hint=1.0,
    )
    painter.end()
    assert image == expected


def test_fetch_context_reuses_covering_cache(monkeypatch, tmp_path: Path) -> None:
    """框选范围和上次整图缓存不完全相同时，仍应沿用盖住这块的本地缓存。"""
    from fx.features.map.infrastructure.map_context import overpass as module

    cache_dir = tmp_path / "map-context"
    cache_dir.mkdir()
    payload = {
        "elements": [
            {
                "type": "way",
                "id": 11,
                "tags": {"highway": "motorway", "name": "兰海高速"},
                "geometry": [
                    {"lon": 105.80, "lat": 32.40},
                    {"lon": 105.95, "lat": 32.50},
                ],
            }
        ]
    }
    wide = (105.80, 32.40, 105.95, 32.50)
    # 测试把应用数据目录指到临时目录，避免读到机器上的真实缓存。
    monkeypatch.setattr(module, "get_app_data_dir", lambda: tmp_path)
    cache_file = module._cache_path(wide)
    cache_file.parent.mkdir(parents=True, exist_ok=True)
    cache_file.write_text(json.dumps(payload), encoding="utf-8")

    def boom(*_args, **_kwargs):
        raise AssertionError("已有覆盖缓存时不应再联网")

    monkeypatch.setattr(module, "_request_overpass", boom)
    inner = (105.84, 32.43, 105.86, 32.44)
    bundle = fetch_context(inner, allow_network=False)
    assert any(feature.name == "兰海高速" for feature in bundle.features)


def test_note_and_legend_keep_side_gaps(qapp) -> None:  # noqa: ARG001
    """说明左侧留边，右侧和图例之间也留出小间隙。"""
    from fx.features.map.infrastructure.map_export.renderer import _legend_geom, _note_layout

    width, height = 1600, 1200
    heading = "工程简要说明"
    body = "啥的萨达撒萨达萨达撒撒大声地洒水大的撒大萨达大萨达撒打算"
    cells = legend_cells_for_sheet(
        LEGEND_CELLS,
        visible_line_keys=("route", "highway", "national", "provincial", "river"),
        visible_place_keys=("city", "town"),
        north_visible=True,
    )
    note = default_note_origin(width, height, heading, body, "Microsoft YaHei")
    *_rest, note_width, _note_height = _note_layout(
        heading,
        body,
        "Microsoft YaHei",
        width,
        sheet_height=height,
    )
    geom = _legend_geom(width, cells)
    legend_left = max(8.0, width - geom.box_width - geom.margin)
    from fx.features.map.infrastructure.map_export.renderer import NOTE_SIDE_GAP

    gap = NOTE_SIDE_GAP
    assert note.x() >= gap
    assert legend_left - (note.x() + note_width) >= gap
    assert legend_left + geom.box_width <= width - geom.margin + 0.5

    from fx.features.map.infrastructure.map_export.renderer import fit_note_beside_legend

    fitted_x, fitted_width = fit_note_beside_legend(
        note_x=note.x(),
        note_width=note_width,
        legend_left=legend_left,
        sheet_width=width,
        gap=gap,
    )
    assert fitted_x >= gap
    assert legend_left - (fitted_x + fitted_width) >= gap
    # 用户把说明拉到图例上时，也要自动收回间隙。
    overlapped_x, overlapped_width = fit_note_beside_legend(
        note_x=legend_left - 40,
        note_width=note_width,
        legend_left=legend_left,
        sheet_width=width,
        gap=gap,
    )
    assert overlapped_x >= gap
    assert legend_left - (overlapped_x + overlapped_width) >= gap
