"""pyovobj GeoDataFrame → MapDocument 桥接，以及混合读取回退。"""

from __future__ import annotations

import struct

import geopandas as gpd
import pytest
from shapely.geometry import LineString, Point, Polygon

from fx.features.map.infrastructure.ovital.model import GeometryKind
from fx.features.map.infrastructure.ovital.ovobj import read_ovobj_bytes
from fx.features.map.infrastructure.ovital.ovobj_pyovobj import geodataframe_to_map_document
from fx.features.map.infrastructure.ovital.reader import read_ovital_bytes


def test_geodataframe_to_map_document_keeps_point_line_polygon() -> None:
    """点、线、面都能收成预览模型。"""
    frame = gpd.GeoDataFrame(
        {
            "NAME": ["塔位A", "路径", "地块"],
            "geometry": [
                Point(103.32, 31.55),
                LineString([(103.0, 31.0), (103.1, 31.1), (103.2, 31.0)]),
                Polygon([(104.0, 32.0), (104.1, 32.0), (104.1, 32.1), (104.0, 32.1), (104.0, 32.0)]),
            ],
        },
        crs="EPSG:4326",
    )
    document = geodataframe_to_map_document(frame, name="桥接.ovobj")
    assert document.source_format == "ovobj"
    assert len(document.features) == 3
    kinds = {
        feature.name: feature.parts[0].kind
        for feature in document.features
    }
    assert kinds["塔位A"] is GeometryKind.POINT
    assert kinds["路径"] is GeometryKind.LINE
    assert kinds["地块"] is GeometryKind.RING
    lon, lat = document.features[0].parts[0].vertices[0]
    assert lon == pytest.approx(103.32)
    assert lat == pytest.approx(31.55)


def test_uncompressed_ovobj_still_reads_via_legacy_fallback() -> None:
    """未压缩样本 pyovobj 解压失败时，自研扫描仍能读出折线。"""
    scale = 100_000_000
    name = "塔A".encode()
    lat = int(31.84 * scale)
    lon = int(105.90 * scale)
    header = struct.pack("<IIqq", 3, 0, lat, lon)
    data = b"OviO" + bytes([len(name)]) + name + b"\x00" + header + b"\x00\x00"
    document = read_ovital_bytes(data, filename="塔.ovobj")
    assert document.source_format == "ovobj"
    assert document.features[0].name == "塔A"
    assert document.features[0].parts[0].kind is GeometryKind.LINE


def test_read_ovobj_bytes_rejects_bad_magic() -> None:
    with pytest.raises(Exception):
        read_ovobj_bytes(b"XXXX" + b"\x00" * 32, name="坏.ovobj")
