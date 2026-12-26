"""离线周边数据：读取、筛选、与在线模式的一致性。

这是公共 Overpass 端点不可用时的主力路径。工地断网、端点限流都靠它。
重点锁住四件事：

1. **类别判定与在线模式一致** —— 同一份数据走两条路必须得到同样结果，
   否则换数据源后图例会变。
2. **``place=village`` 只在 node 上才算村庄** —— 这是实测踩到的：
   把 GeoJSON 的 Point 当 way 传进去，村庄整层会静默丢失。
3. **范围筛选要排除远方要素** —— 否则一份全国数据会把所有道路都画进来。
4. **``.osm.pbf`` 明确拒绝并给出解决路径** —— 不能让用户以为支持。
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from fx.features.map.infrastructure.map_context import (
    LOCAL_ATTRIBUTION,
    SUPPORTED_SUFFIXES,
    build_index,
    load_offline_context,
    read_local_file,
)
from fx.features.map.infrastructure.map_context.model import ContextCategory
from fx.features.map.infrastructure.ovital import GeometryKind

_GUANGYUAN = (105.830, 32.425, 105.875, 32.445)


def _write_geojson(tmp_path: Path, features: list[dict]) -> Path:
    """把 GeoJSON 写进临时文件。"""
    path = tmp_path / "data.geojson"
    path.write_text(
        json.dumps({"type": "FeatureCollection", "features": features}, ensure_ascii=False),
        encoding="utf-8",
    )
    return path


def _line(coords: list[list[float]], **properties: object) -> dict:
    """造一个 LineString feature。"""
    return {
        "type": "Feature",
        "properties": properties,
        "geometry": {"type": "LineString", "coordinates": coords},
    }


def _point(lon: float, lat: float, **properties: object) -> dict:
    """造一个 Point feature。"""
    return {
        "type": "Feature",
        "properties": properties,
        "geometry": {"type": "Point", "coordinates": [lon, lat]},
    }


# ------------------------------------------------------------------ 读取


def test_reads_river_and_highway(tmp_path: Path) -> None:
    """河流和高速是最基本的两层，必须读出来。"""
    path = _write_geojson(
        tmp_path,
        [
            _line([[105.8400, 32.4300], [105.8500, 32.4400]], waterway="river", name="嘉陵江"),
            _line([[105.8350, 32.4280], [105.8700, 32.4420]], highway="motorway", ref="G5"),
        ],
    )
    features = read_local_file(path)
    categories = {feature.name or "G5": feature.category for feature in features}
    assert ContextCategory.RIVER in categories.values()
    assert ContextCategory.HIGHWAY in categories.values()
    names = {feature.name for feature in features}
    assert "嘉陵江" in names


def test_skips_irrelevant_features(tmp_path: Path) -> None:
    """建筑物、土地利用这些与地图环境无关，必须跳过，否则图例会被塞满。"""
    path = _write_geojson(
        tmp_path,
        [
            _line([[105.84, 32.43], [105.85, 32.44]], building="yes"),
            _line([[105.84, 32.43], [105.85, 32.44]], landuse="forest"),
            _line([[105.84, 32.43], [105.85, 32.44]], waterway="river"),
        ],
    )
    features = read_local_file(path)
    assert len(features) == 1
    assert features[0].category is ContextCategory.RIVER


def test_village_point_is_recognized(tmp_path: Path) -> None:
    """
    ``place=village`` 的 **Point** 要认成村庄。

    实测踩到的 bug：GeoJSON 没有 OSM 的 node/way 概念，若一律当 way 传进
    分类函数，村庄会被判为「认不出」而整层丢失。GeoJSON 的 ``Point``
    对应 OSM 的 ``node``。
    """
    path = _write_geojson(tmp_path, [_point(105.8600, 32.4390, place="village", name="上西坝")])
    features = read_local_file(path)
    assert len(features) == 1
    assert features[0].category is ContextCategory.VILLAGE
    assert features[0].parts[0].kind is GeometryKind.POINT


def test_town_point_is_recognized(tmp_path: Path) -> None:
    """乡镇同理，且类别要与村庄区分开（图例字号不同）。"""
    path = _write_geojson(tmp_path, [_point(105.8600, 32.4390, place="town", name="利州")])
    features = read_local_file(path)
    assert features[0].category is ContextCategory.TOWN


def test_polygon_becomes_closed_ring(tmp_path: Path) -> None:
    """多边形（河面、水库）要转成闭合环，否则画出来是个缺口的形状。"""
    path = _write_geojson(
        tmp_path,
        [
            {
                "type": "Feature",
                "properties": {"waterway": "river"},
                "geometry": {
                    "type": "Polygon",
                    "coordinates": [[[105.84, 32.43], [105.85, 32.43], [105.85, 32.44], [105.84, 32.43]]],
                },
            }
        ],
    )
    features = read_local_file(path)
    assert features[0].parts[0].kind is GeometryKind.RING
    vertices = features[0].parts[0].vertices
    assert vertices[0] == vertices[-1], "闭合环首尾必须相同"


def test_multilinestring_yields_multiple_parts(tmp_path: Path) -> None:
    """``MultiLineString`` 要拆成多段，否则只能画出第一段。"""
    path = _write_geojson(
        tmp_path,
        [
            {
                "type": "Feature",
                "properties": {"highway": "primary"},
                "geometry": {
                    "type": "MultiLineString",
                    "coordinates": [
                        [[105.84, 32.43], [105.85, 32.44]],
                        [[105.86, 32.43], [105.87, 32.44]],
                    ],
                },
            }
        ],
    )
    features = read_local_file(path)
    assert len(features[0].parts) == 2


def test_name_falls_back_to_ref(tmp_path: Path) -> None:
    """道路常没有 name，只有编号（ref）。图例要能显示 ``G5`` 而不是空白。"""
    path = _write_geojson(tmp_path, [_line([[105.84, 32.43], [105.85, 32.44]], highway="motorway", ref="G5")])
    features = read_local_file(path)
    assert features[0].name == "G5"


def test_chinese_name_preferred(tmp_path: Path) -> None:
    """同时有中英文名时优先中文，因为导出图是给国内用户看的。"""
    path = _write_geojson(
        tmp_path,
        [_line([[105.84, 32.43], [105.85, 32.44]], waterway="river", name="Jialing", **{"name:zh": "嘉陵江"})],
    )
    features = read_local_file(path)
    assert features[0].name == "嘉陵江"


def test_invalid_coordinates_are_dropped(tmp_path: Path) -> None:
    """经纬度超出范围的是坏数据，不能让它把视图缩放搞崩。"""
    path = _write_geojson(
        tmp_path,
        [_line([[999.0, 32.43], [105.85, 32.44]], waterway="river")],
    )
    features = read_local_file(path)
    # 只剩一个有效点，不足两个顶点，整条被丢弃。
    assert features == []


# ------------------------------------------------------------------ 格式


def test_rejects_pbf_with_actionable_message(tmp_path: Path) -> None:
    """
    ``.osm.pbf`` 不支持，但报错必须告诉用户怎么办。

    只说"不支持"会让人卡住；给出 ``osmium export`` 这一条命令就够了。
    """
    path = tmp_path / "data.osm.pbf"
    path.write_bytes(b"\x00\x01\x02")
    with pytest.raises(ValueError, match="osmium"):
        read_local_file(path)


def test_supported_suffixes_do_not_include_pbf() -> None:
    """后缀白名单里不能有 pbf，否则用户会以为能直接读。"""
    assert ".pbf" not in SUPPORTED_SUFFIXES
    assert ".geojson" in SUPPORTED_SUFFIXES
    assert ".osm" in SUPPORTED_SUFFIXES


def test_reads_overpass_style_osm_json(tmp_path: Path) -> None:
    """
    OSM JSON（Overpass 风格）也要支持。

    用户可能从别处保存了一份 Overpass 响应，能直接当离线数据用。
    """
    path = tmp_path / "data.osm"
    path.write_text(
        json.dumps(
            {
                "elements": [
                    {
                        "type": "way",
                        "id": 1,
                        "tags": {"waterway": "river", "name": "嘉陵江"},
                        "geometry": [{"lat": 32.43, "lon": 105.84}, {"lat": 32.44, "lon": 105.85}],
                    }
                ]
            },
            ensure_ascii=False,
        ),
        encoding="utf-8",
    )
    features = read_local_file(path)
    assert len(features) == 1
    assert features[0].category is ContextCategory.RIVER


def test_broken_json_returns_empty_instead_of_raising(tmp_path: Path) -> None:
    """文件坏了要返回空、记日志，不能把整个导出流程炸掉。"""
    path = tmp_path / "bad.geojson"
    path.write_text("{ this is not json", encoding="utf-8")
    assert read_local_file(path) == []


# ------------------------------------------------------------------ 范围筛选


def test_filters_out_distant_features(tmp_path: Path) -> None:
    """
    范围外的要素必须排除。

    用户可能拿一份全省数据，不过滤的话会把几百公里外的道路都画进来，
    导出图会变成一团乱线。
    """
    path = _write_geojson(
        tmp_path,
        [
            _line([[105.8400, 32.4300], [105.8500, 32.4400]], waterway="river", name="近的"),
            _line([[106.5000, 33.5000], [106.5100, 33.5100]], waterway="river", name="远的"),
        ],
    )
    bundle = load_offline_context(_GUANGYUAN, data_file=path)
    names = {feature.name for feature in bundle.features}
    assert "近的" in names
    assert "远的" not in names


def test_returns_local_attribution(tmp_path: Path) -> None:
    """来源说明要标明是本地数据，不能谎称来自 Overpass。"""
    path = _write_geojson(tmp_path, [_line([[105.84, 32.43], [105.85, 32.44]], waterway="river")])
    bundle = load_offline_context(_GUANGYUAN, data_file=path)
    assert bundle.attribution == LOCAL_ATTRIBUTION


def test_empty_area_explains_why(tmp_path: Path) -> None:
    """范围里没有要素时，说明要能区分于"文件读不出来"。"""
    path = _write_geojson(tmp_path, [_line([[105.84, 32.43], [105.85, 32.44]], waterway="river")])
    bundle = load_offline_context((100.0, 20.0, 100.1, 20.1), data_file=path)
    assert bundle.is_empty
    assert "没有" in bundle.attribution


def test_index_reuse_gives_same_result(tmp_path: Path) -> None:
    """复用索引与现读现建必须得到同样结果——批量导出要靠复用索引提速。"""
    path = _write_geojson(
        tmp_path,
        [
            _line([[105.8400, 32.4300], [105.8500, 32.4400]], waterway="river", name="A"),
            _line([[105.8550, 32.4300], [105.8650, 32.4400]], highway="primary", name="B"),
        ],
    )
    features = read_local_file(path)
    index = build_index(features)
    via_index = load_offline_context(_GUANGYUAN, index=index, features=features)
    via_file = load_offline_context(_GUANGYUAN, data_file=path)
    assert {feature.id for feature in via_index.features} == {feature.id for feature in via_file.features}


def test_feature_crossing_boundary_is_kept_whole(tmp_path: Path) -> None:
    """
    跨出边界的道路要完整保留，不能裁掉。

    导出时本来就会画到图外一点；裁掉会看到断头路，读图的人会以为路断了。
    """
    path = _write_geojson(
        tmp_path,
        [_line([[105.80, 32.42], [105.90, 32.45]], highway="motorway", name="长路")],
    )
    bundle = load_offline_context(_GUANGYUAN, data_file=path)
    assert len(bundle.features) == 1
    vertices = bundle.features[0].parts[0].vertices
    assert len(vertices) == 2, "顶点被裁掉了"


# ------------------------------------------------------------------ 接入 fetch_context


def test_fetch_context_prefers_offline_over_network(tmp_path: Path, monkeypatch) -> None:
    """
    给了本地数据就优先用，不去联网。

    工地没网，本地数据是可靠来源；在线端点又经常限流。顺序反了会让
    每次导出都先等一遍网络超时。
    """
    from fx.features.map.infrastructure.map_context import overpass as module

    path = _write_geojson(tmp_path, [_line([[105.8400, 32.4300], [105.8500, 32.4400]], waterway="river")])
    called: list[int] = []

    def fake_request(*_args, **_kwargs):
        called.append(1)

    monkeypatch.setattr(module, "_request_overpass", fake_request)
    monkeypatch.setattr(module, "_cache_path", lambda _bounds: tmp_path / "none.json")

    bundle = module.fetch_context(_GUANGYUAN, offline_data=path)
    assert not bundle.is_empty
    assert called == [], "有本地数据时不该联网"


def test_fetch_context_offline_without_data_reports_clearly(tmp_path: Path, monkeypatch) -> None:
    """完全离线且没本地数据时，说明要告诉用户该配什么。"""
    from fx.features.map.infrastructure.map_context import overpass as module

    monkeypatch.setattr(module, "_cache_path", lambda _bounds: tmp_path / "none.json")
    bundle = module.fetch_context(_GUANGYUAN, allow_network=False)
    assert bundle.is_empty
    assert "本地" in bundle.attribution or "离线" in bundle.attribution


def test_cache_takes_precedence_over_offline(tmp_path: Path, monkeypatch) -> None:
    """有缓存时直接命中，连本地文件都不读——缓存是最快的。"""
    from fx.features.map.infrastructure.map_context import overpass as module

    cache_file = tmp_path / "cache.json"
    cache_file.write_text(
        json.dumps(
            {
                "fx_route_relations": True,
                "elements": [
                    {
                        "type": "way",
                        "id": 99,
                        "tags": {"waterway": "river", "name": "缓存里的河"},
                        "geometry": [{"lat": 32.43, "lon": 105.84}, {"lat": 32.44, "lon": 105.85}],
                    }
                ]
            },
            ensure_ascii=False,
        ),
        encoding="utf-8",
    )
    monkeypatch.setattr(module, "_cache_path", lambda _bounds: cache_file)

    path = _write_geojson(tmp_path, [_line([[105.84, 32.43], [105.85, 32.44]], waterway="river", name="本地")])
    bundle = module.fetch_context(_GUANGYUAN, offline_data=path)
    assert [feature.name for feature in bundle.features] == ["缓存里的河"]
