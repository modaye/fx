"""坐标系纠偏、Web 墨卡托和走廊放平。投影公式来自 pyproj / mercantile，这里只锁住结果。"""

from __future__ import annotations

import math

from PySide6.QtCore import QPointF

from fx.features.map.infrastructure.ovital import GeometryKind, MapDocument, MapFeature, MapPart, read_ovital_bytes
from fx.features.map.infrastructure.ovital.model import SourceCrs
from fx.features.map.infrastructure.ovital.projection import (
    MapCamera,
    WebMercatorProjector,
    parse_source_crs,
    tile_mercator_bounds,
    zoom_for_scale,
)
from fx.features.map.presentation.widgets.map_canvas import OvitalMapCanvas
from fx.features.map.presentation.widgets.tile_layer import tile_draw_transform

_GUANGYUAN = (105.9, 31.84)


def test_cgcs2000_stays_within_a_meter_of_wgs84() -> None:
    """pyproj 的 4490→4326 在没有格网时几乎是恒等。不该把线路挪出山谷。"""
    wgs = WebMercatorProjector(SourceCrs.WGS84).project_one(*_GUANGYUAN)
    cgcs = WebMercatorProjector(SourceCrs.CGCS2000).project_one(*_GUANGYUAN)
    assert math.hypot(wgs[0] - cgcs[0], wgs[1] - cgcs[1]) < 1.0


def test_gcj02_shifts_hundreds_of_meters() -> None:
    """火星坐标不纠偏时，广元这一带会离开 WGS84 影像几百米。"""
    wgs = WebMercatorProjector(SourceCrs.WGS84).project_one(*_GUANGYUAN)
    gcj = WebMercatorProjector(SourceCrs.GCJ02).project_one(*_GUANGYUAN)
    assert math.hypot(wgs[0] - gcj[0], wgs[1] - gcj[1]) > 200.0


def test_parse_source_crs_prefers_the_offset_that_matters() -> None:
    assert parse_source_crs(["CGCS2000"]) is SourceCrs.CGCS2000
    assert parse_source_crs(["GCJ-02"]) is SourceCrs.GCJ02
    assert parse_source_crs(["GCJ02", "CGCS2000"]) is SourceCrs.GCJ02
    assert parse_source_crs([]) is SourceCrs.UNKNOWN


def test_ovkml_gcj_label_is_recorded() -> None:
    data = b"""<?xml version="1.0"?>
<kml xmlns="http://www.opengis.net/kml/2.2"><Document>
<Placemark><name>N0</name><OvCoordType>GCJ-02</OvCoordType>
<Point><coordinates>105.9,31.84,0</coordinates></Point></Placemark>
</Document></kml>"""
    document = read_ovital_bytes(data, filename="火星.ovkml")
    assert document.source_crs is SourceCrs.GCJ02
    assert "GCJ-02" in document.coordinate_note


def test_tile_bounds_contain_the_projected_point() -> None:
    lon, lat = _GUANGYUAN
    x, y = WebMercatorProjector(SourceCrs.WGS84).project_one(lon, lat)
    zoom = 12
    import mercantile

    tile = mercantile.tile(lon, lat, zoom)
    west, south, east, north = tile_mercator_bounds(tile.x, tile.y, zoom)
    assert west <= x <= east
    assert south <= y <= north
    assert zoom_for_scale(1 / 20) >= 1


def test_southbound_corridor_lays_flat(qapp) -> None:  # noqa: ARG001
    """南北向线路放平后，起点在左、终点在右，屏幕上几乎水平。"""
    document = MapDocument(
        name="走廊",
        source_format="ovkml",
        coordinate_note="测试",
        features=(
            MapFeature(
                id="line",
                name="主线",
                folder="路径",
                parts=(MapPart(GeometryKind.LINE, ((105.90, 31.84), (105.92, 31.17))),),
            ),
        ),
        source_crs=SourceCrs.CGCS2000,
    )
    canvas = OvitalMapCanvas(basemap=False)
    canvas.resize(900, 600)
    canvas.set_document(document)
    canvas.fit_view()
    start = canvas.project_lonlat(105.90, 31.84)
    end = canvas.project_lonlat(105.92, 31.17)
    screen_start = canvas._world_to_screen(*start)  # noqa: SLF001
    screen_end = canvas._world_to_screen(*end)  # noqa: SLF001
    assert screen_end.x() > screen_start.x() + 100
    assert abs(screen_end.y() - screen_start.y()) < 2.0


def test_view_transform_matches_camera_and_tile(qapp) -> None:  # noqa: ARG001
    """瓦片像素和线路必须经过同一套 QTransform，否则影像和线会对不齐。"""
    canvas = OvitalMapCanvas(basemap=False)
    canvas.resize(800, 600)
    canvas._camera.center_x = 1_000_000  # noqa: SLF001
    canvas._camera.center_y = 3_000_000  # noqa: SLF001
    canvas._camera.scale = 0.02  # noqa: SLF001
    canvas._camera.set_rotation(math.radians(80))  # noqa: SLF001
    world = QPointF(1_000_100, 3_000_050)
    mapped = canvas._view_transform().map(world)  # noqa: SLF001
    expected = canvas._world_to_screen(world.x(), world.y())  # noqa: SLF001
    assert abs(mapped.x() - expected.x()) < 1e-3
    assert abs(mapped.y() - expected.y()) < 1e-3

    west, _south, east, north = tile_mercator_bounds(10, 20, 8)
    span = east - west
    tile_transform = tile_draw_transform(canvas._view_transform(), west, north, span)  # noqa: SLF001
    corner = tile_transform.map(QPointF(0, 0))
    expected_corner = canvas._world_to_screen(west, north)  # noqa: SLF001
    assert abs(corner.x() - expected_corner.x()) < 1e-2
    assert abs(corner.y() - expected_corner.y()) < 1e-2
    opposite = tile_transform.map(QPointF(256, 256))
    expected_opposite = canvas._world_to_screen(east, north - span)  # noqa: SLF001
    assert abs(opposite.x() - expected_opposite.x()) < 1e-2
    assert abs(opposite.y() - expected_opposite.y()) < 1e-2


def test_overriding_crs_moves_the_same_point(qapp) -> None:  # noqa: ARG001
    document = read_ovital_bytes(
        b"""<?xml version="1.0"?><kml xmlns="http://www.opengis.net/kml/2.2"><Document>
        <Placemark><name>N0</name><OvCoordType>CGCS2000</OvCoordType>
        <Point><coordinates>105.9,31.84,0</coordinates></Point></Placemark>
        </Document></kml>""",
        filename="点.ovkml",
    )
    canvas = OvitalMapCanvas(basemap=False)
    canvas.resize(400, 300)
    canvas.set_document(document)
    as_file = canvas.project_lonlat(105.9, 31.84)
    canvas.set_source_crs(SourceCrs.GCJ02)
    as_gcj = canvas.project_lonlat(105.9, 31.84)
    assert math.hypot(as_file[0] - as_gcj[0], as_file[1] - as_gcj[1]) > 200.0
    canvas.set_source_crs(None)
    restored = canvas.project_lonlat(105.9, 31.84)
    assert math.hypot(restored[0] - as_file[0], restored[1] - as_file[1]) < 1.0


def test_align_rotation_points_south_to_the_right() -> None:
    rotation = MapCamera.align_rotation(0.0, -1000.0)
    camera = MapCamera()
    camera.set_rotation(rotation)
    screen_x, screen_y = camera.world_to_screen(0.0, -1000.0, 0.0, 0.0)
    assert screen_x > 100
    assert abs(screen_y) < 1e-6
