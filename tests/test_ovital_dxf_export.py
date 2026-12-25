"""DXF 导出的坐标、图层与实体数量。

覆盖三件事：

1. 坐标必须是高斯-克吕格米制坐标，能直接在 CAD 里量距离；
2. 线、点、标注分别落在自己的图层上，不能全挤在 ``0`` 层；
3. 几何数量与源文档一致，不丢不重。
"""

from __future__ import annotations

import math
from pathlib import Path

import pytest
from pyproj import CRS, Transformer

from fx.features.map.infrastructure.ovital import GeometryKind, MapDocument, MapFeature, MapPart, SourceCrs
from fx.features.map.infrastructure.ovital.dxf_export import (
    export_document_to_dxf,
    plan_projection,
)

_ABA_OVKML = Path(
    r"e:\SoftWare\xwechat_files\wxid_kpge8ei2vwm122_4e9b\msg\file\2026-11\阿坝施工7标.ovkml"
)

_LINE = ((103.3206, 31.5507), (103.3400, 31.5600), (103.3600, 31.5700))
_TOWER = (103.3450, 31.5550)


def _document(**overrides: object) -> MapDocument:
    """一份最小工程：一条线、两个塔位点。"""
    features = (
        MapFeature(
            id="line-1",
            name="L回",
            folder="线路",
            parts=(MapPart(GeometryKind.LINE, _LINE),),
        ),
        MapFeature(
            id="tower-1",
            name="L回_04",
            folder="塔位",
            parts=(MapPart(GeometryKind.POINT, (_TOWER,)),),
        ),
        MapFeature(
            id="tower-2",
            name="L回_05",
            folder="塔位",
            parts=(MapPart(GeometryKind.POINT, ((103.3500, 31.5560),)),),
        ),
    )
    defaults: dict[str, object] = {
        "name": "导出样本",
        "source_format": "ovkml",
        "coordinate_note": "测试",
        "features": features,
        "source_crs": SourceCrs.CGCS2000,
    }
    defaults.update(overrides)
    return MapDocument(**defaults)  # type: ignore[arg-type]


def _read_dxf(path: Path) -> str:
    """读成统一换行，便于按行断言（cadcore 写出的是 LF）。"""
    return path.read_text(encoding="utf-8", errors="strict").replace("\r\n", "\n")


def test_projection_picks_zone_by_longitude() -> None:
    """带号按经度中位数选：阿坝 103°E 落在第 34 带（中央经线 102°E）。"""
    projection = plan_projection((103.16, 31.53, 103.51, 31.58))

    assert projection.zone == 34
    assert projection.central_meridian == 102
    assert "第 34 带" in projection.label


def test_projection_epsg_matches_zone() -> None:
    """
    EPSG 编码必须真的是「第 34 带 带带号」。

    这里踩过坑：``4500 + zone`` 得到的 4534 是**中央经线 75°E** 的带，
    投出来东坐标差 34 个百万位，但文件仍能正常打开，不专门断言就发现不了。
    """
    projection = plan_projection((103.16, 31.53, 103.51, 31.58))

    assert projection.epsg == 4522
    name = CRS.from_epsg(projection.epsg).name
    assert "zone 34" in name
    # 带前缀的名称只写带号，中央经线要另外核对；
    # 4534（CM 75E）是曾经错用的那个，必须排除。
    assert "CM 75E" not in name
    assert CRS.from_epsg(projection.epsg).coordinate_operation is not None


def test_projection_without_bounds_falls_back() -> None:
    """没有范围时不能抛异常，退回第 34 带。"""
    projection = plan_projection(None)

    assert projection.zone == 34


def test_exported_coordinates_are_gauss_kruger_meters(tmp_path: Path) -> None:
    """导出的坐标要和 pyproj 直接算的高斯投影一致，单位米。"""
    document = _document()
    target = tmp_path / "out.dxf"

    result = export_document_to_dxf(document, target)

    transformer = Transformer.from_crs("EPSG:4490", f"EPSG:{result.projection.epsg}", always_xy=True)
    expected_x, expected_y = transformer.transform(*_TOWER)
    text = _read_dxf(target)
    # 点坐标写在 10 / 20 组码上，找一个与我们算的值相差不到 1mm 的
    found = _has_point_near(text, expected_x, expected_y)
    assert found, f"DXF 里找不到 ({expected_x:.2f}, {expected_y:.2f})"


def test_coordinate_magnitudes_are_plausible() -> None:
    """
    坐标量级必须符合高斯投影常识。

    阿坝一带（约 31.5°N）的北坐标应在 340 万~350 万米；
    东坐标带 34 带前缀，应在 3420 万~3470 万米。量级不对说明带号算错了。
    """
    document = _document()
    projection = plan_projection(document.bounds())
    transformer = Transformer.from_crs("EPSG:4490", f"EPSG:{projection.epsg}", always_xy=True)

    x, y = transformer.transform(*_TOWER)

    assert 34_000_000 < x < 35_000_000, f"东坐标 {x:.0f} 不像第 34 带"
    assert 3_400_000 < y < 3_500_000, f"北坐标 {y:.0f} 不像 31.5°N"


def _has_point_near(text: str, x: float, y: float, tolerance: float = 1e-3) -> bool:
    """在 DXF 文本里找一对相邻的 10/20 坐标值。"""
    lines = text.split("\n")
    xs = [float(lines[i + 1]) for i in range(len(lines) - 1) if lines[i].strip() == "10" and _is_number(lines[i + 1])]
    ys = [float(lines[i + 1]) for i in range(len(lines) - 1) if lines[i].strip() == "20" and _is_number(lines[i + 1])]
    return any(abs(px - x) < tolerance for px in xs) and any(abs(py - y) < tolerance for py in ys)


def _is_number(text: str) -> bool:
    try:
        float(text)
    except ValueError:
        return False
    return True


def test_entities_split_into_semantic_layers(tmp_path: Path) -> None:
    """线、点、标注各占一层，不能都落在 0 层。"""
    target = tmp_path / "layers.dxf"

    result = export_document_to_dxf(_document(), target)
    text = _read_dxf(target)

    assert result.line_count == 1
    assert result.point_count == 2
    assert result.label_count == 2
    assert text.count("  8\n线路\n") == 1
    assert text.count("  8\n塔位点\n") == 2
    assert text.count("  8\n标注\n") == 2
    # 图层表里必须真的登记了这三个图层，否则 CAD 会把实体并回 0 层
    assert "  2\n线路\n" in text
    assert "  2\n塔位点\n" in text
    assert "  2\n标注\n" in text


def test_layers_can_be_read_back(tmp_path: Path) -> None:
    """用 cadcore 重新打开，图层和实体类型都要能认出来。"""
    cadcore = pytest.importorskip("cadcore")
    target = tmp_path / "roundtrip.dxf"

    export_document_to_dxf(_document(), target)
    reopened = cadcore.CadDocument.open(str(target))

    assert {"线路", "塔位点", "标注"} <= set(reopened.layer_names())
    counts = reopened.entity_type_counts()
    assert counts.get("LwPolyline") == 1
    assert counts.get("Point") == 2
    assert counts.get("Text") == 2


def test_points_and_labels_can_be_skipped(tmp_path: Path) -> None:
    """只要线时不应写出点和文字。"""
    target = tmp_path / "lines_only.dxf"

    result = export_document_to_dxf(_document(), target, include_points=False, include_labels=False)

    assert result.point_count == 0
    assert result.label_count == 0
    assert result.line_count == 1


def test_ring_is_written_as_closed_polyline(tmp_path: Path) -> None:
    """闭合环要以「闭合多段线」写出，不能在 CAD 里看出一条缺口。"""
    ring = (
        (103.32, 31.55),
        (103.33, 31.55),
        (103.33, 31.56),
        (103.32, 31.56),
        (103.32, 31.55),
    )
    document = _document(
        features=(
            MapFeature(
                id="ring-1",
                name="砍伐范围",
                folder="面",
                parts=(MapPart(GeometryKind.RING, ring),),
            ),
        )
    )
    target = tmp_path / "ring.dxf"

    result = export_document_to_dxf(document, target)

    assert result.line_count == 1
    text = _read_dxf(target)
    # LWPOLYLINE 的闭合标志是 70 组码的第 0 位
    assert _has_closed_flag(text)


def _has_closed_flag(text: str) -> bool:
    lines = text.split("\n")
    for index, line in enumerate(lines):
        if line.strip() == "70":
            try:
                value = int(lines[index + 1])
            except (ValueError, IndexError):
                continue
            if value & 1:
                return True
    return False


def test_real_aba_export_keeps_all_features(tmp_path: Path) -> None:
    """真实工程：51 条线、98 个塔位点都要导出，且不报错。"""
    if not _ABA_OVKML.is_file():
        pytest.skip("缺少阿坝施工7标 ovkml 样本")
    from fx.features.map.infrastructure.ovital import read_ovital_bytes

    document = read_ovital_bytes(_ABA_OVKML.read_bytes(), filename=_ABA_OVKML.name)
    target = tmp_path / "aba.dxf"

    result = export_document_to_dxf(document, target)

    assert result.skipped == []
    assert result.line_count == 51
    assert result.point_count == 98
    assert result.label_count == 98
    assert target.stat().st_size > 100_000


def test_export_reports_usable_length(tmp_path: Path) -> None:
    """CAD 里量出的线长应接近地表实际长度，误差在 1% 以内。"""
    document = _document()
    target = tmp_path / "length.dxf"

    result = export_document_to_dxf(document, target, include_points=False, include_labels=False)

    transformer = Transformer.from_crs("EPSG:4490", f"EPSG:{result.projection.epsg}", always_xy=True)
    projected = [transformer.transform(lon, lat) for lon, lat in _LINE]
    expected = sum(
        math.dist(projected[i], projected[i + 1]) for i in range(len(projected) - 1)
    )

    measured = _polyline_length(_read_dxf(target))
    assert measured == pytest.approx(expected, rel=0.01)


def _polyline_length(text: str) -> float:
    """取出 DXF 里 LWPOLYLINE 的顶点，算总长。

    只在 ``LWPOLYLINE`` 实体段内取 ``10``/``20`` 组码：文件头里的 UCS 原点等
    也用同样的组码，混进来会算出天文数字。每个顶点的组码顺序是
    ``10 x / 20 y / 40 起宽 / 41 末宽 / 42 凸度``，按顺序取值即可。
    """
    lines = [line.strip() for line in text.split("\n")]
    total = 0.0
    index = 0
    while index < len(lines):
        if lines[index] != "0" or index + 1 >= len(lines) or lines[index + 1] != "LWPOLYLINE":
            index += 1
            continue
        points: list[tuple[float, float]] = []
        cursor = index + 2
        pending_x: float | None = None
        while cursor < len(lines) - 1:
            code = lines[cursor]
            # 「0 + 非数字」才是下一条实体的开始。图层组码 70 的值常是 "0"，
            # 只看 "0" 会把闭合标志的值误当成分隔符，提前结束解析。
            if code == "0" and _as_float(lines[cursor + 1]) is None:
                break
            value = _as_float(lines[cursor + 1])
            if code == "10" and value is not None:
                pending_x = value
            elif code == "20" and value is not None and pending_x is not None:
                points.append((pending_x, value))
                pending_x = None
            cursor += 1
        total += sum(math.dist(points[i], points[i + 1]) for i in range(len(points) - 1))
        index = cursor
    return total


def _as_float(text: str) -> float | None:
    try:
        return float(text)
    except ValueError:
        return None
