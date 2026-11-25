"""奥维地图读取：KML 地物、OVOBJ 坐标记录，以及真实样本回归。"""

from __future__ import annotations

import struct
from pathlib import Path

import pytest

from fx.services.ovital import (
    GeometryKind,
    OvitalDecodeError,
    OvitalFormatError,
    read_ovital_bytes,
)

_REAL_OVKML = Path(
    r"e:\SoftWare\xwechat_files\wxid_kpge8ei2vwm122_4e9b\msg\file\2026-11\广元II500千伏输变电工程.ovkml"
)
_REAL_OVOBJ = Path(r"c:\Users\TaiHui\Desktop\demo2.ovobj")

_KML = """<?xml version="1.0" encoding="UTF-8"?>
<kml xmlns="http://www.opengis.net/kml/2.2">
<Document>
  <name>测试工程</name>
  <Folder>
    <name>标注</name>
    <Placemark>
      <name>N0</name>
      <OvCoordType>CGCS2000</OvCoordType>
      <Point><coordinates>105.9,31.84,0</coordinates></Point>
    </Placemark>
  </Folder>
  <Folder>
    <name>线路</name>
    <Placemark>
      <name>导线</name>
      <LineString><coordinates>105.9,31.84,0 105.91,31.85,0</coordinates></LineString>
    </Placemark>
    <Placemark>
      <name>站址</name>
      <Polygon>
        <outerBoundaryIs>
          <LinearRing>
            <coordinates>105.9,31.84,0 105.91,31.84,0 105.91,31.85,0 105.9,31.84,0</coordinates>
          </LinearRing>
        </outerBoundaryIs>
      </Polygon>
    </Placemark>
  </Folder>
  <Placemark>
    <Point><coordinates>106,32,0</coordinates></Point>
  </Placemark>
  <Placemark>
    <name>空的</name>
    <Point><coordinates> </coordinates></Point>
  </Placemark>
</Document>
</kml>
"""


def test_ovkml_reads_points_lines_rings_and_coordinate_note() -> None:
    document = read_ovital_bytes(_KML.encode("utf-8"), filename="测试.ovkml")

    assert document.name == "测试工程"
    assert document.source_format == "ovkml"
    assert "CGCS2000" in document.coordinate_note
    assert [feature.name for feature in document.features] == ["N0", "导线", "站址", "未命名"]
    assert document.features[0].folder == "标注"
    assert document.features[0].parts[0].kind is GeometryKind.POINT
    assert document.features[1].folder == "线路"
    assert document.features[1].parts[0].kind is GeometryKind.LINE
    assert document.features[2].parts[0].kind is GeometryKind.RING
    assert document.features[3].folder == ""
    assert document.bounds() == (105.9, 31.84, 106.0, 32.0)


def test_ovkml_accepts_utf8_bom() -> None:
    data = b"\xef\xbb\xbf" + _KML.encode("utf-8")
    document = read_ovital_bytes(data, filename="带签名.kml")
    assert document.features[0].name == "N0"


def test_ovkml_without_geometry_is_rejected() -> None:
    data = b'<?xml version="1.0"?><kml xmlns="http://www.opengis.net/kml/2.2"><Document/></kml>'
    with pytest.raises(OvitalDecodeError):
        read_ovital_bytes(data, filename="空.ovkml")


def test_unknown_bytes_are_rejected() -> None:
    with pytest.raises(OvitalFormatError):
        read_ovital_bytes(b"not-a-map", filename="笔记.txt")


def test_ovobj_decodes_a_named_polyline() -> None:
    document = read_ovital_bytes(_sample_ovobj(), filename="塔.ovobj")

    assert document.source_format == "ovobj"
    assert len(document.features) == 1
    feature = document.features[0]
    assert feature.name == "塔A"
    assert feature.parts[0].kind is GeometryKind.LINE
    assert feature.point_count == 3
    lon, lat = feature.parts[0].vertices[0]
    assert lon == pytest.approx(105.90)
    assert lat == pytest.approx(31.84)


def test_real_ovkml_preview_sample() -> None:
    """用户提供的输变电工程：塔号点和线路都应能读出来。"""
    if not _REAL_OVKML.is_file():
        pytest.skip("缺少广元 ovkml 样本")
    document = read_ovital_bytes(_REAL_OVKML.read_bytes(), filename=_REAL_OVKML.name)
    names = {feature.name for feature in document.features}
    assert document.source_format == "ovkml"
    assert "N0" in names
    assert len(document.features) == 764
    assert document.point_count == 2639
    assert "CGCS2000" in document.coordinate_note


def test_real_ovobj_preview_sample() -> None:
    """研究成果对照的 demo2：命名记录和总点数保持稳定。"""
    if not _REAL_OVOBJ.is_file():
        pytest.skip("缺少 demo2.ovobj 样本")
    document = read_ovital_bytes(_REAL_OVOBJ.read_bytes(), filename=_REAL_OVOBJ.name)
    names = {feature.name for feature in document.features}
    assert document.source_format == "ovobj"
    assert "南水北调-中线" in names
    assert len(document.features) == 24
    assert document.point_count == 212_118


def _sample_ovobj() -> bytes:
    """三条重合点的最小 OVOBJ。名称用长度前缀放在坐标头前面。"""
    scale = 100_000_000
    name = "塔A".encode("utf-8")
    lat = int(31.84 * scale)
    lon = int(105.90 * scale)
    header = struct.pack("<IIqq", 3, 0, lat, lon)
    return b"OviO" + bytes([len(name)]) + name + b"\x00" + header + b"\x00\x00"
