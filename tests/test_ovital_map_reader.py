"""奥维地图读取：KML 地物、OVOBJ 坐标记录，以及真实样本回归。"""

from __future__ import annotations

import struct
import xml.etree.ElementTree as ET
from pathlib import Path

import pytest

from fx.features.map.infrastructure.ovital import (
    GeometryKind,
    OvitalDecodeError,
    OvitalFormatError,
    read_ovital_bytes,
)

_REAL_OVKML = Path(
    r"e:\SoftWare\xwechat_files\wxid_kpge8ei2vwm122_4e9b\msg\file\2026-11\广元II500千伏输变电工程.ovkml"
)
_REAL_OVOBJ = Path(r"c:\Users\TaiHui\Desktop\demo2.ovobj")

_REAL_ABA_OVOBJ = Path(
    r"e:\SoftWare\xwechat_files\wxid_kpge8ei2vwm122_4e9b\msg\file\2026-11\阿坝施工7标.ovobj"
)
_REAL_ABA_OVKML = Path(
    r"e:\SoftWare\xwechat_files\wxid_kpge8ei2vwm122_4e9b\msg\file\2026-11\阿坝施工7标.ovkml"
)

_ABA_FEATURE_COUNT = 149
"""ovkml 里 159 个地标，其中 10 个是线路首点的重复标记（``OvIgnore``），过滤后 149 个。"""

_ABA_POINT_COUNT = 98
"""塔位点与跨越点。它们用双精度坐标存储，折线扫描器一条也读不到。"""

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
    assert document.source_crs.value == "cgcs2000"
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


_OVKML_WITH_HIDDEN_POINT = """<?xml version="1.0" encoding="UTF-8"?>
<kml xmlns="http://www.opengis.net/kml/2.2">
<Document>
  <name>样式样本</name>
  <Folder>
    <name>交叉跨越</name>
    <Placemark>
      <name>跨线</name>
      <Style><LineStyle><color>7cff0000</color><width>3</width></LineStyle></Style>
      <OvCoordType>CGCS2000</OvCoordType>
      <LineString><coordinates>105.9,31.84,0 105.91,31.85,0</coordinates></LineString>
    </Placemark>
    <Placemark>
      <name>跨线</name>
      <Style><IconStyle><Icon /></IconStyle></Style>
      <OvCoordType>CGCS2000</OvCoordType>
      <Point><coordinates>105.9,31.84,0</coordinates></Point>
      <OvAttr><OvIgnore>1</OvIgnore></OvAttr>
    </Placemark>
  </Folder>
</Document>
</kml>
"""


def test_ovkml_skips_placemarks_hidden_by_ovital() -> None:
    """奥维给线路首点写的 OvIgnore 辅助点不能在预览里变成重复条目。"""
    document = read_ovital_bytes(_OVKML_WITH_HIDDEN_POINT.encode(), filename="样式.ovkml")

    assert [feature.name for feature in document.features] == ["跨线"]
    assert document.features[0].parts[0].kind is GeometryKind.LINE


_OVKML_WITH_ANNOTATIONS = """<?xml version="1.0" encoding="UTF-8"?>
<kml xmlns="http://www.opengis.net/kml/2.2">
<Document>
  <name>带标注</name>
  <Placemark>
    <name>导线</name>
    <LineString><coordinates>105.9,31.84,0 105.91,31.85,0</coordinates></LineString>
  </Placemark>
  <Folder>
    <name>施工标注</name>
    <ExtendedData>
      <Data name="fx:annotationFolder"><value>1</value></Data>
    </ExtendedData>
    <Placemark>
      <name>项目部</name>
      <ExtendedData><Data name="fx:kind"><value>pin</value></Data></ExtendedData>
      <Point><coordinates>105.905,31.845,0</coordinates></Point>
    </Placemark>
    <Placemark>
      <name>围栏</name>
      <ExtendedData><Data name="fx:kind"><value>line</value></Data></ExtendedData>
      <LineString><coordinates>105.90,31.84,0 105.91,31.84,0 105.91,31.85,0</coordinates></LineString>
    </Placemark>
  </Folder>
</Document>
</kml>
"""


def test_ovkml_skips_construction_annotation_folder() -> None:
    """施工标注由标注层读取，不能再进项目对象，否则同一条线会画两遍。"""
    document = read_ovital_bytes(_OVKML_WITH_ANNOTATIONS.encode(), filename="标注.ovkml")

    assert [feature.name for feature in document.features] == ["导线"]


def test_ovkml_annotation_only_file_is_readable() -> None:
    """只有施工标注的文件仍能打开，对象列表为空，标注层再读图钉和折线。"""
    data = """<?xml version="1.0" encoding="UTF-8"?>
<kml xmlns="http://www.opengis.net/kml/2.2">
<Document>
  <Folder>
    <name>施工标注</name>
    <ExtendedData>
      <Data name="fx:annotationFolder"><value>1</value></Data>
    </ExtendedData>
    <Placemark>
      <name>项目部</name>
      <ExtendedData><Data name="fx:kind"><value>pin</value></Data></ExtendedData>
      <Point><coordinates>105.9,31.84,0</coordinates></Point>
    </Placemark>
  </Folder>
</Document>
</kml>
"""
    document = read_ovital_bytes(data.encode(), filename="只有标注.kml")
    assert document.features == ()


def test_ovkml_reads_line_style() -> None:
    """KML 颜色是 aabbggrr：7cff0000 是半透明蓝色（bb=ff），宽 3。"""
    document = read_ovital_bytes(_OVKML_WITH_HIDDEN_POINT.encode(), filename="样式.ovkml")

    style = document.features[0].style
    assert style is not None
    assert style.color == "#0000ff"
    assert style.opacity == pytest.approx(0x7C / 255)
    assert style.width == pytest.approx(3.0)


def test_ovkml_without_style_falls_back() -> None:
    """没有 Style 的地物 ``style`` 为 ``None``，交给画布按文件夹配色。"""
    document = read_ovital_bytes(_KML.encode(), filename="测试.ovkml")

    assert all(feature.style is None for feature in document.features)


def test_real_aba_ovkml_hides_duplicate_first_points() -> None:
    """真实样本：159 个地标里有 10 个是带 OvIgnore 的线路首点，读过之后剩 149 个。"""
    if not _REAL_ABA_OVKML.is_file():
        pytest.skip("缺少阿坝施工7标 ovkml 样本")
    document = read_ovital_bytes(_REAL_ABA_OVKML.read_bytes(), filename=_REAL_ABA_OVKML.name)

    assert len(document.features) == _ABA_FEATURE_COUNT
    styled = [feature for feature in document.features if feature.style is not None and not feature.style.is_empty]
    assert len(styled) == 51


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
    from fx.features.map.infrastructure.map_export.sheet_edit import feature_style_key
    from fx.features.map.infrastructure.ovital.model import GeometryKind

    routes = [
        feature
        for feature in document.features
        if any(part.kind is GeometryKind.LINE for part in feature.parts)
    ]
    assert routes
    assert all(feature_style_key(feature.folder, feature.name) == "route" for feature in routes)
    assert feature_style_key("广元II500千伏输变电工程-初设 / 标注-塔号", "NR110") == "route"
    assert feature_style_key("广元II500千伏输变电工程-初设 / 塔基", "塔基_110") == "route"
    assert feature_style_key("线路", "110kV干线") == "kv"
    assert all(feature_style_key(feature.folder, feature.name) == "route" for feature in document.features)


def test_real_ovobj_preview_sample() -> None:
    """研究成果对照的 demo2：命名记录、总点数，以及点标记都要读出来。"""
    if not _REAL_OVOBJ.is_file():
        pytest.skip("缺少 demo2.ovobj 样本")
    document = read_ovital_bytes(_REAL_OVOBJ.read_bytes(), filename=_REAL_OVOBJ.name)
    names = {feature.name for feature in document.features}
    assert document.source_format == "ovobj"
    assert "南水北调-中线" in names
    assert len(document.features) == 50
    assert document.point_count == 212_145


def test_real_aba_ovobj_reads_tower_points() -> None:
    """施工现场文件：点标记（塔位）必须读全，不能只剩几条线。"""
    if not _REAL_ABA_OVOBJ.is_file():
        pytest.skip("缺少阿坝施工7标样本")
    document = read_ovital_bytes(_REAL_ABA_OVOBJ.read_bytes(), filename=_REAL_ABA_OVOBJ.name)
    names = {feature.name for feature in document.features}
    assert len(document.features) == _ABA_FEATURE_COUNT
    points = [
        feature
        for feature in document.features
        if feature.parts and all(part.kind is GeometryKind.POINT for part in feature.parts)
    ]
    assert len(points) == _ABA_POINT_COUNT
    assert {"L回_04", "R回_21", "3L001/J3L001", "2R068"} <= names
    # 两点线（交叉跨越）也要保留，不能因为点数少被丢掉。
    assert "220kV孟汶一、二回" in names
    assert "35kV大卡线" in names


def test_real_aba_ovobj_matches_ovkml() -> None:
    """同一工程的 ovkml 是明文坐标，用来当 ovobj 解码的外部对照。"""
    if not (_REAL_ABA_OVOBJ.is_file() and _REAL_ABA_OVKML.is_file()):
        pytest.skip("缺少阿坝施工7标样本")
    document = read_ovital_bytes(_REAL_ABA_OVOBJ.read_bytes(), filename=_REAL_ABA_OVOBJ.name)
    decoded = {}
    for feature in document.features:
        decoded[feature.name] = [vertex for part in feature.parts for vertex in part.vertices]

    root = ET.fromstring(_REAL_ABA_OVKML.read_bytes().lstrip(b"\xef\xbb\xbf"))
    checked = 0
    for placemark in root.iter():
        if placemark.tag.rsplit("}", 1)[-1] != "Placemark":
            continue
        label = ""
        ignored = False
        for child in placemark:
            tag = child.tag.rsplit("}", 1)[-1]
            if tag == "name" and child.text:
                label = child.text.strip()
            if tag == "OvAttr" and any(node.tag.rsplit("}", 1)[-1] == "OvIgnore" for node in child):
                ignored = True
        if ignored:
            continue
        coordinates = [
            node.text.split()
            for node in placemark.iter()
            if node.tag.rsplit("}", 1)[-1] == "coordinates" and node.text
        ]
        if not coordinates:
            continue
        assert label in decoded, f"ovobj 少了 {label}"
        lon, lat = (float(value) for value in coordinates[0][0].split(",")[:2])
        first_lon, first_lat = decoded[label][0]
        assert lon == pytest.approx(first_lon, abs=1e-6), label
        assert lat == pytest.approx(first_lat, abs=1e-6), label
        checked += 1
    assert checked == _ABA_FEATURE_COUNT


def _sample_ovobj() -> bytes:
    """三条重合点的最小 OVOBJ。名称用长度前缀放在坐标头前面。"""
    scale = 100_000_000
    name = "塔A".encode()
    lat = int(31.84 * scale)
    lon = int(105.90 * scale)
    header = struct.pack("<IIqq", 3, 0, lat, lon)
    return b"OviO" + bytes([len(name)]) + name + b"\x00" + header + b"\x00\x00"


def test_ovobj_reads_two_point_line() -> None:
    """两点的交叉跨越记录是有效地物，不能被当成点数太少而丢掉。"""
    scale = 100_000_000
    name = "跨越大线".encode()
    header = struct.pack("<IIqq", 2, 0, int(31.84 * scale), int(105.90 * scale))
    # 一个增量：纬度 +0.001 度，经度 +0.001 度。标签字 4 -> k=1。
    delta = bytes([0x04, 0x00, 0x00])
    data = b"OviO" + bytes([len(name)]) + name + b"\x00\x00" + header + delta

    document = read_ovital_bytes(data, filename="跨越.ovobj")

    assert len(document.features) == 1
    feature = document.features[0]
    assert feature.name == "跨越大线"
    assert feature.parts[0].kind is GeometryKind.LINE
    assert feature.point_count == 2


def test_ovobj_reads_point_marker_with_double_coordinates() -> None:
    """塔位点是双精度坐标 + 15 字节样式块 + 名称，折线扫描器读不到这一类。"""
    name = "L回_04".encode()
    style = bytes(15)
    point = struct.pack("<dd", 31.55075092, 103.32066677) + style + bytes([len(name)]) + name + b"\x00"
    # 前面放一条普通折线，确认两类记录能同时读出来。
    line = _sample_ovobj()
    data = line + point

    document = read_ovital_bytes(data, filename="塔位.ovobj")

    names = {feature.name for feature in document.features}
    assert names == {"塔A", "L回_04"}
    marker = next(feature for feature in document.features if feature.name == "L回_04")
    assert marker.parts[0].kind is GeometryKind.POINT
    lon, lat = marker.parts[0].vertices[0]
    assert lon == pytest.approx(103.32066677, abs=1e-9)
    assert lat == pytest.approx(31.55075092, abs=1e-9)


def test_ovobj_ignores_zero_coordinate_placeholder() -> None:
    """文件夹记录用 (0, 0) 占位，不能被读成地点。"""
    name = "交叉跨越".encode()
    placeholder = struct.pack("<dd", 0.0, 0.0) + bytes(15) + bytes([len(name)]) + name + b"\x00"
    data = _sample_ovobj() + placeholder

    document = read_ovital_bytes(data, filename="占位.ovobj")

    assert [feature.name for feature in document.features] == ["塔A"]
