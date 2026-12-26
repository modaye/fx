"""区域上下文与渲染图导出。

三组用例：

1. Overpass 查询串的生成，以及把返回的 JSON 正确归类成河流 / 道路 / 村庄。
2. 瓦片编号与像素矩形：范围太大要报错，而不是悄悄裁掉一块。
3. 渲染出图：能出图、尺寸正确、要素与上下文都画上、缺底图时仍能出图。

这一组不做联网，也不依赖外部瓦片服务——用合成数据锁住行为。
真实数据的端到端验证见 ``tests/test_map_export_live.py``（默认跳过）。
"""

from __future__ import annotations

import pytest
from PySide6.QtGui import QColor, QImage

from fx.features.map.infrastructure.map_context import (
    ContextBundle,
    ContextCategory,
    ContextFeature,
    build_overpass_query,
    parse_overpass_payload,
)
from fx.features.map.infrastructure.map_export import (
    ExportOptions,
    covering_tile_keys,
    render_map_image,
    tile_pixel_rect,
)
from fx.features.map.infrastructure.map_export.renderer import sheet_frame
from fx.features.map.infrastructure.ovital import (
    GeometryKind,
    MapDocument,
    MapFeature,
    MapPart,
    SourceCrs,
)
from fx.features.map.drawing.tile_sources import ESRI_WORLD_IMAGERY, TileGrid, TileSource

_GUANGYUAN = (105.84, 32.43)


def _document(*, crs: SourceCrs = SourceCrs.WGS84) -> MapDocument:
    """一条折线加两个塔位，范围约 3 公里。"""
    line = MapFeature(
        id="line",
        name="N1-N3 导线",
        folder="线路",
        parts=(
            MapPart(
                GeometryKind.LINE,
                (
                    (105.8420, 32.4350),
                    (105.8600, 32.4405),
                    (105.8765, 32.4455),
                ),
            ),
        ),
    )
    towers = MapFeature(
        id="towers",
        name="塔位",
        folder="塔位",
        parts=(MapPart(GeometryKind.POINT, ((105.8420, 32.4350), (105.8765, 32.4455))),),
    )
    return MapDocument(
        name="样本",
        source_format="ovkml",
        coordinate_note="测试",
        features=(line, towers),
        source_crs=crs,
    )


def _context() -> ContextBundle:
    """一条河、一条高速、一个村。"""
    river = ContextFeature(
        id="way/1",
        category=ContextCategory.RIVER,
        parts=(
            MapPart(
                GeometryKind.LINE,
                ((105.8450, 32.4300), (105.8500, 32.4400), (105.8600, 32.4460)),
            ),
        ),
        name="嘉陵江",
    )
    highway = ContextFeature(
        id="way/2",
        category=ContextCategory.HIGHWAY,
        parts=(MapPart(GeometryKind.LINE, ((105.8410, 32.4380), (105.8750, 32.4430))),),
        name="G5",
    )
    village = ContextFeature(
        id="node/3",
        category=ContextCategory.VILLAGE,
        parts=(MapPart(GeometryKind.POINT, ((105.8650, 32.4370),)),),
        name="上西坝",
    )
    return ContextBundle(features=(river, highway, village), bounds=(105.84, 32.43, 105.877, 32.446))


# ------------------------------------------------------------------ 查询串


def test_query_uses_overpass_bbox_order() -> None:
    """Overpass 的 bbox 顺序是 (南, 西, 北, 东)，写反了会查出地球另一侧。"""
    query = build_overpass_query((105.80, 32.40, 105.90, 32.50))
    assert "(32.400000,105.800000,32.500000,105.900000)" in query


def test_query_asks_for_each_context_category() -> None:
    """河流、道路、村庄必须都在查询里，否则导出图上就缺那一层。"""
    query = build_overpass_query((105.80, 32.40, 105.90, 32.50))
    assert 'waterway"="river' in query
    assert 'highway"~"^(motorway' in query
    assert 'place"~"^(village' in query
    assert 'relation["type"="route"]' in query
    assert "out geom;" in query
    assert "out body;" in query


def test_query_expands_degenerate_bounds() -> None:
    """单点地物（塔位）的包围盒宽高为 0，必须撑开，否则查不到任何周边信息。"""
    query = build_overpass_query((105.84, 32.43, 105.84, 32.43))
    # 撑开后南边界小于北边界，且跨度约 0.002 度。
    numbers = query.split("(")[-1].split(")")[0].split(",")
    south, west, north, east = (float(value) for value in numbers)
    assert north - south == pytest.approx(0.002, abs=1e-6)
    assert east - west == pytest.approx(0.002, abs=1e-6)


# ------------------------------------------------------------------ 解析


def test_parse_classifies_by_tags() -> None:
    """按 tag 归类：river 优先于 stream，村庄按 place 认。"""
    payload = {
        "elements": [
            {
                "type": "way",
                "id": 10,
                "tags": {"waterway": "river", "name": "嘉陵江"},
                "geometry": [{"lat": 32.43, "lon": 105.84}, {"lat": 32.44, "lon": 105.85}],
            },
            {
                "type": "way",
                "id": 11,
                "tags": {"waterway": "stream"},
                "geometry": [{"lat": 32.431, "lon": 105.841}, {"lat": 32.432, "lon": 105.842}],
            },
            {
                "type": "way",
                "id": 12,
                "tags": {"highway": "motorway", "ref": "G5"},
                "geometry": [{"lat": 32.43, "lon": 105.84}, {"lat": 32.44, "lon": 105.85}],
            },
            {
                "type": "node",
                "id": 13,
                "tags": {"place": "village", "name": "上西坝"},
                "lat": 32.437,
                "lon": 105.865,
            },
        ]
    }
    bundle = parse_overpass_payload(payload)
    categories = {feature.id: feature.category for feature in bundle.features}
    assert categories["way/10"] is ContextCategory.RIVER
    assert categories["way/11"] is ContextCategory.STREAM
    assert categories["way/12"] is ContextCategory.HIGHWAY
    assert categories["node/13"] is ContextCategory.VILLAGE

    names = {feature.id: feature.name for feature in bundle.features}
    # 高速没有 name 时用 ref，图例和标注才有东西可写。
    assert names["way/12"] == "G5"
    assert names["node/13"] == "上西坝"
    places = {feature.id: feature.place for feature in bundle.features}
    assert places["node/13"] == "village"


def test_parse_skips_unknown_tags_and_degenerate_geometry() -> None:
    """不认识的 tag、少于两个顶点的折线都要丢掉。宁可少画，不要画错。"""
    payload = {
        "elements": [
            {"type": "way", "id": 1, "tags": {"building": "yes"}, "geometry": [{"lat": 32.4, "lon": 105.8}] * 2},
            {
                "type": "way",
                "id": 2,
                "tags": {"highway": "residential"},
                "geometry": [{"lat": 32.4, "lon": 105.8}],
            },
        ]
    }
    bundle = parse_overpass_payload(payload)
    assert bundle.is_empty


def test_parse_marks_closed_way_as_ring() -> None:
    """首尾重合且顶点够多的 way 是闭合环（水面、区域），绘制时才能连回起点。"""
    ring = [
        {"lat": 32.430, "lon": 105.840},
        {"lat": 32.430, "lon": 105.845},
        {"lat": 32.435, "lon": 105.845},
        {"lat": 32.435, "lon": 105.840},
        {"lat": 32.430, "lon": 105.840},
    ]
    bundle = parse_overpass_payload(
        {"elements": [{"type": "way", "id": 7, "tags": {"waterway": "river"}, "geometry": ring}]}
    )
    assert bundle.features[0].parts[0].kind is GeometryKind.RING


def test_bundle_reports_present_categories_in_declared_order() -> None:
    """图例顺序必须稳定，不能随数据里要素出现的先后跳动。"""
    bundle = _context()
    present = bundle.present_categories()
    assert present == [ContextCategory.RIVER, ContextCategory.HIGHWAY, ContextCategory.VILLAGE]


# ------------------------------------------------------------------ 端点降级


def test_failed_endpoint_is_logged_at_debug_not_warning() -> None:
    """
    单个端点失败只能记 DEBUG，不能记 WARNING。

    公共 Overpass 端点返回 502 是常态，而我们本来就有多端点兜底。
    记成 WARNING 会让用户每次导出都看到红字，误以为功能坏了。

    用 loguru 自己的 sink 收集，``caplog`` 抓不到——loguru 不经过标准 logging。
    """
    from loguru import logger

    from fx.features.map.infrastructure.map_context import overpass as module

    module.reset_endpoint_health()
    records: list[tuple[str, str]] = []
    sink_id = logger.add(lambda message: records.append((message.record["level"].name, message.record["message"])))
    try:
        result = module._request_overpass("query", endpoints=("http://127.0.0.1:1/interpreter",))
    finally:
        logger.remove(sink_id)
        module.reset_endpoint_health()

    assert result is None
    warnings = [message for level, message in records if level == "WARNING"]
    # 只有一个端点且全失败 —— 这属于"全部失败"，应恰好一条 WARNING。
    assert len(warnings) == 1, f"全部失败应只有 1 条警告，实际 {warnings}"
    assert "全部" in warnings[0]


def test_partial_failure_produces_no_warning(monkeypatch) -> None:
    """有端点成功时，前面失败的端点不该产生任何 WARNING。"""
    from loguru import logger

    from fx.features.map.infrastructure.map_context import overpass as module

    module.reset_endpoint_health()
    calls: list[str] = []

    def fake_urlopen(request, timeout=None):
        url = request.full_url
        calls.append(url)
        if "bad" in url:
            raise OSError("模拟失败")

        class _Response:
            def __enter__(self_inner):
                return self_inner

            def __exit__(self_inner, *_args):
                return False

            def read(self_inner):
                return b'{"elements": [{"type": "way", "id": 1}]}'

        return _Response()

    monkeypatch.setattr("urllib.request.urlopen", fake_urlopen)
    records: list[tuple[str, str]] = []
    sink_id = logger.add(lambda message: records.append((message.record["level"].name, message.record["message"])))
    try:
        result = module._request_overpass("q", endpoints=("http://bad/interpreter", "http://good/interpreter"))
    finally:
        logger.remove(sink_id)
        module.reset_endpoint_health()

    assert result is not None and result.get("elements")
    assert calls == ["http://bad/interpreter", "http://good/interpreter"], "应按顺序试到成功的那个"
    warnings = [message for level, message in records if level == "WARNING"]
    assert warnings == [], f"部分失败不该有警告，实际：{warnings}"


def test_failed_endpoint_moves_to_the_back(monkeypatch) -> None:
    """
    失败过的端点要排到最后，避免每次导出都先去撞同一个已知失效的端点。

    这是 502 反复出现在日志里的直接原因：每次都先试主端点、等它失败，再降级。
    """
    from fx.features.map.infrastructure.map_context import overpass as module

    module.reset_endpoint_health()
    calls: list[str] = []

    def fake_urlopen(request, timeout=None):
        url = request.full_url
        calls.append(url)
        if "primary" in url:
            raise OSError("主端点挂了")

        class _Response:
            def __enter__(self_inner):
                return self_inner

            def __exit__(self_inner, *_args):
                return False

            def read(self_inner):
                # 必须带一个要素：空结果会被判为"数据可能不全"，不算成功。
                return b'{"elements": [{"type": "way", "id": 1}]}'

        return _Response()

    monkeypatch.setattr("urllib.request.urlopen", fake_urlopen)
    endpoints = ("http://primary/interpreter", "http://backup/interpreter")
    try:
        # 第一次：主端点失败，降级成功。
        module._request_overpass("q", endpoints=endpoints)
        assert calls == ["http://primary/interpreter", "http://backup/interpreter"]

        # 第二次：主端点已降级，应该直接走备份。
        calls.clear()
        module._request_overpass("q", endpoints=endpoints)
        assert calls == ["http://backup/interpreter"], f"第二次仍先撞主端点：{calls}"
    finally:
        module.reset_endpoint_health()


def test_endpoint_recovers_after_success(monkeypatch) -> None:
    """端点成功一次后就该恢复优先顺序，不能永久打入冷宫。"""
    from fx.features.map.infrastructure.map_context import overpass as module

    module.reset_endpoint_health()
    state = {"fail": True}

    def fake_urlopen(request, timeout=None):
        if "primary" in request.full_url and state["fail"]:
            raise OSError("临时故障")

        class _Response:
            def __enter__(self_inner):
                return self_inner

            def __exit__(self_inner, *_args):
                return False

            def read(self_inner):
                return b'{"elements": [{"type": "way", "id": 1}]}'

        return _Response()

    monkeypatch.setattr("urllib.request.urlopen", fake_urlopen)
    endpoints = ("http://primary/interpreter", "http://backup/interpreter")
    try:
        module._request_overpass("q", endpoints=endpoints)
        assert module._endpoint_failures.get("http://primary/interpreter", 0) >= 1

        state["fail"] = False
        # 主端点恢复后，再成功一次就把失败记录清掉。
        module._request_overpass("q", endpoints=("http://primary/interpreter",))
        assert "http://primary/interpreter" not in module._endpoint_failures
    finally:
        module.reset_endpoint_health()


def test_empty_result_is_not_accepted_as_success(monkeypatch) -> None:
    """
    合法但为空的响应不算成功，要继续试下一个端点。

    实测 ``overpass.osm.ch`` 对中国区域**任何查询都返回合法空 JSON**
    （连"任意 way 限制 5 个"都是 0 要素）。如果把它当成功，用户导出图上会
    静悄悄地少掉整层河流道路，而日志里一切正常——这是最危险的失败模式。
    """
    from fx.features.map.infrastructure.map_context import overpass as module

    module.reset_endpoint_health()
    calls: list[str] = []

    def fake_urlopen(request, timeout=None):
        url = request.full_url
        calls.append(url)

        class _Response:
            def __init__(self_inner, body: bytes) -> None:
                self_inner._body = body

            def __enter__(self_inner):
                return self_inner

            def __exit__(self_inner, *_args):
                return False

            def read(self_inner):
                return self_inner._body

        if "incomplete" in url:
            return _Response(b'{"elements": []}')
        return _Response(b'{"elements": [{"type": "way", "id": 7}]}')

    monkeypatch.setattr("urllib.request.urlopen", fake_urlopen)
    try:
        result = module._request_overpass(
            "q",
            endpoints=("http://incomplete/interpreter", "http://full/interpreter"),
        )
    finally:
        module.reset_endpoint_health()

    assert result is not None
    assert result["elements"], "空结果被当成了成功"
    assert calls == ["http://incomplete/interpreter", "http://full/interpreter"]


def test_html_error_page_is_rejected(monkeypatch) -> None:
    """
    超载端点返回的 HTML 错误页必须被识别出来。

    这是实测踩到的：``osm.ch`` 返回 ``Content-Type: text/html`` 的 XHTML 页面，
    以 ``<?xml`` 开头，直接 ``json.loads`` 会抛异常，如果被吞掉就变成
    "0 个要素"静默降级。
    """
    from fx.features.map.infrastructure.map_context import overpass as module

    module.reset_endpoint_health()
    html = (
        b'<?xml version="1.0" encoding="UTF-8"?>\n'
        b'<!DOCTYPE html PUBLIC "-//W3C//DTD XHTML 1.0 Strict//EN">'
        b'<html><body>Server at capacity</body></html>'
    )
    calls: list[str] = []

    def fake_urlopen(request, timeout=None):
        url = request.full_url
        calls.append(url)

        class _Response:
            def __enter__(self_inner):
                return self_inner

            def __exit__(self_inner, *_args):
                return False

            def read(self_inner):
                return html if "overloaded" in url else b'{"elements": [{"type": "way", "id": 3}]}'

        return _Response()

    monkeypatch.setattr("urllib.request.urlopen", fake_urlopen)
    try:
        result = module._request_overpass(
            "q",
            endpoints=("http://overloaded/interpreter", "http://healthy/interpreter"),
        )
    finally:
        module.reset_endpoint_health()

    assert result is not None
    assert result["elements"]
    assert calls == ["http://overloaded/interpreter", "http://healthy/interpreter"]


def test_empty_reply_plus_failure_is_not_trusted(monkeypatch) -> None:
    """
    有端点答复"空"、同时有端点直接失败时，不能断言"这块区域没数据"。

    实测场景：``overpass-osm.ch`` 对中国区域永远返回合法空 JSON，
    而真正有数据的端点正被限流。如果相信那个空结果，用户导出图上会
    静悄悄地少掉整层河流道路，且日志一切"正常"。

    正确做法：返回 ``None``（表示"这次没取到"），而不是空 payload。
    """
    from fx.features.map.infrastructure.map_context import overpass as module

    module.reset_endpoint_health()

    def fake_urlopen(request, timeout=None):
        url = request.full_url
        if "broken" in url:
            raise OSError("服务过载")

        class _Response:
            def __enter__(self_inner):
                return self_inner

            def __exit__(self_inner, *_args):
                return False

            def read(self_inner):
                return b'{"elements": []}'

        return _Response()

    monkeypatch.setattr("urllib.request.urlopen", fake_urlopen)
    try:
        result = module._request_overpass(
            "q",
            endpoints=("http://broken/interpreter", "http://empty-mirror/interpreter"),
        )
    finally:
        module.reset_endpoint_health()

    assert result is None, "残缺镜像的空答复被当成了'这里确实没数据'"


def test_unanimous_empty_reply_is_trusted(monkeypatch) -> None:
    """所有端点都一致答复为空时，可以相信这块区域确实没有要素。"""
    from fx.features.map.infrastructure.map_context import overpass as module

    module.reset_endpoint_health()

    def fake_urlopen(request, timeout=None):
        class _Response:
            def __enter__(self_inner):
                return self_inner

            def __exit__(self_inner, *_args):
                return False

            def read(self_inner):
                return b'{"elements": []}'

        return _Response()

    monkeypatch.setattr("urllib.request.urlopen", fake_urlopen)
    try:
        result = module._request_overpass(
            "q",
            endpoints=("http://a/interpreter", "http://b/interpreter"),
        )
    finally:
        module.reset_endpoint_health()

    assert result is not None
    assert result["elements"] == []


def test_total_budget_caps_the_wait(monkeypatch) -> None:
    """
    总耗时有上限，不能 4 个端点各等满超时。

    实测：主端点 502 立刻失败，但两个超时端点会各耗满 20 秒，
    用户面对 63 秒的"正在获取周边要素"会以为程序卡死。
    """
    from fx.features.map.infrastructure.map_context import overpass as module

    module.reset_endpoint_health()
    calls: list[str] = []

    def fake_urlopen(request, timeout=None):
        calls.append(request.full_url)
        raise TimeoutError("模拟超时")

    monkeypatch.setattr("urllib.request.urlopen", fake_urlopen)
    # 把预算压到 0，模拟"已经等太久"。
    monkeypatch.setattr(module, "_BUDGET_S", 0.0)
    try:
        result = module._request_overpass(
            "q",
            endpoints=("http://a/interpreter", "http://b/interpreter", "http://c/interpreter"),
        )
    finally:
        module.reset_endpoint_health()

    assert result is None
    assert calls == [], f"预算已用尽却仍在请求：{calls}"


def test_all_endpoints_failing_reports_network_failure(monkeypatch, tmp_path) -> None:
    """
    全部端点不可用时，bundle 的说明要能区分"网络失败"和"确实没数据"。

    两者都返回空 bundle，但提示完全不同：前者该建议重试，后者是正常情况。
    """
    from fx.features.map.infrastructure.map_context import overpass as module

    module.reset_endpoint_health()

    def boom(_query, **_kwargs):
        # 真实实现里所有端点都失败时返回 None，不抛异常。
        return None

    monkeypatch.setattr(module, "_request_overpass", boom)
    monkeypatch.setattr(module, "_cache_path", lambda _bounds: tmp_path / "none.json")

    bundle = module.fetch_context((105.84, 32.43, 105.85, 32.44), use_cache=False)
    assert bundle.is_empty
    assert "失败" in bundle.attribution, f"没有说明是取数失败：{bundle.attribution!r}"
    module.reset_endpoint_health()


def test_network_failure_is_not_cached(monkeypatch, tmp_path) -> None:
    """
    取数失败绝不能写缓存。

    否则一次网络故障会被永久记成"这块地方没数据"，以后再也不查了——
    用户换到有网的机器上导出，周边要素仍然永远缺失。
    """
    from fx.features.map.infrastructure.map_context import overpass as module

    module.reset_endpoint_health()
    cache_file = tmp_path / "cache.json"
    monkeypatch.setattr(module, "_cache_path", lambda _bounds: cache_file)
    monkeypatch.setattr(module, "_request_overpass", lambda _q, **_kw: None)

    bundle = module.fetch_context((105.84, 32.43, 105.85, 32.44), use_cache=True)
    assert bundle.is_empty
    assert not cache_file.exists(), "取数失败被写进了缓存"
    module.reset_endpoint_health()


# ------------------------------------------------------------------ 瓦片


def test_covering_tiles_rejects_oversized_requests() -> None:
    """
    范围过大时必须报错，不能像预览那样"只留中心附近"。

    预览是交互式的，用户能自己缩回来；导出是一次性的，悄悄裁掉一块会得到
    一张缺角的图，而且当事人不知道缺了什么。
    """
    world = (0.0, 0.0, 40_000_000.0, 20_000_000.0)
    with pytest.raises(ValueError, match="超过上限"):
        covering_tile_keys(world, 16, limit=64)


def test_covering_tiles_covers_the_whole_bounds() -> None:
    """返回的瓦片必须完整盖住请求范围，边界不落空。"""
    from fx.features.map.infrastructure.ovital.projection import tile_mercator_bounds

    bounds = (-1_600_000.0, 3_900_000.0, -1_400_000.0, 4_100_000.0)
    keys = covering_tile_keys(bounds, 6)
    assert keys
    west = min(tile_mercator_bounds(tx, ty, zoom)[0] for zoom, tx, ty in keys)
    east = max(tile_mercator_bounds(tx, ty, zoom)[2] for zoom, tx, ty in keys)
    south = min(tile_mercator_bounds(tx, ty, zoom)[1] for zoom, tx, ty in keys)
    north = max(tile_mercator_bounds(tx, ty, zoom)[3] for zoom, tx, ty in keys)
    assert west <= bounds[0] and east >= bounds[2]
    assert south <= bounds[1] and north >= bounds[3]


def test_tile_pixel_rect_maps_corners_to_export_pixels() -> None:
    """瓦片像素矩形要和世界坐标到像素的线性映射一致，否则影像和线路会错开。"""
    from fx.features.map.infrastructure.ovital.projection import tile_mercator_bounds

    zoom, tx, ty = 10, 815, 415
    west, south, east, north = tile_mercator_bounds(tx, ty, zoom)
    span_x = east - west
    span_y = north - south
    # 范围从该瓦片的左下角起、向右上扩到 2×2 张瓦片。
    bounds = (west, south, west + span_x * 2, south + span_y * 2)
    left, top, width, height = tile_pixel_rect(tx, ty, zoom, bounds, (800, 800))
    # 这块范围正好是 2×2 张瓦片，每张应占 400×400 像素。
    assert (width, height) == pytest.approx((400.0, 400.0), abs=1e-6)
    # 范围从该瓦片的南边界起向北扩两张，所以该瓦片落在上半部分：
    # left=0，top=400（图像 y 向下）。
    assert left == pytest.approx(0.0, abs=1e-6)
    assert top == pytest.approx(400.0, abs=1e-6)

    # 它正下方那张瓦片应落在下半部分。
    _left, below_top, _width, _height = tile_pixel_rect(tx, ty + 1, zoom, bounds, (800, 800))
    assert below_top == pytest.approx(800.0, abs=1e-6)


# ------------------------------------------------------------------ 渲染


@pytest.fixture
def rendered(qapp):
    """一张无底图的导出图。测试环境不联网，底图留空。"""
    return render_map_image(_document(), _context(), ExportOptions(width=800, height=600, basemap=None))


def test_render_returns_requested_size(rendered) -> None:
    assert (rendered.image.width(), rendered.image.height()) == (800, 600)


def test_render_counts_features_and_context(rendered) -> None:
    """统计要能反映实际画上的内容，状态栏提示直接用它。"""
    assert rendered.feature_count == 2
    assert dict(rendered.context_counts) == {
        ContextCategory.RIVER: 1,
        ContextCategory.HIGHWAY: 1,
        ContextCategory.VILLAGE: 1,
    }
    assert rendered.context_count == 3


def test_render_summary_mentions_counts(rendered) -> None:
    summary = rendered.summary()
    assert "800×600" in summary
    assert "2 个项目要素" in summary
    assert "3 个周边要素" in summary


def test_render_draws_something_other_than_background(qapp) -> None:
    """出图不能是一片空白。至少要有一批像素偏离底色。"""
    result = render_map_image(_document(), _context(), ExportOptions(width=600, height=400, basemap=None))
    image = result.image.convertToFormat(QImage.Format.Format_RGB32)
    background = QColor("#ffffff").rgb()
    changed = 0
    for y in range(0, image.height(), 3):
        for x in range(0, image.width(), 3):
            if image.pixel(x, y) != background:
                changed += 1
    assert changed > 100, f"只有 {changed} 个采样点被画上，图基本是空的"


def test_render_without_context_still_works() -> None:
    """没有周边数据时也应该能出图，只是少一层。"""
    result = render_map_image(_document(), None, ExportOptions(width=400, height=300, basemap=None))
    assert result.context_count == 0
    assert result.feature_count == 2


def test_render_rejects_empty_document() -> None:
    """一份空文档 + 空上下文必须明确报错，而不是给出一张纯色图。"""
    empty = MapDocument(name="空", source_format="ovkml", coordinate_note="", features=())
    with pytest.raises(ValueError, match="没有可绘制的要素"):
        render_map_image(empty, None, ExportOptions(width=400, height=300))


def test_render_rejects_tiny_size() -> None:
    """尺寸小到画不出东西时提前报错，避免下游拿到一张废图。"""
    with pytest.raises(ValueError, match="导出尺寸过小"):
        render_map_image(_document(), None, ExportOptions(width=32, height=32))


def test_hiding_features_keeps_the_same_extent() -> None:
    """
    关掉"绘制项目要素"只是不画，不应该改变导出范围。

    范围若跟着图层开关变，同一份数据勾一下选框就会得到两张内容不同的图。
    """
    with_features = render_map_image(_document(), _context(), ExportOptions(width=500, height=400, basemap=None))
    without = render_map_image(
        _document(),
        _context(),
        ExportOptions(width=500, height=400, basemap=None, draw_project_features=False),
    )
    assert without.feature_count == 0
    assert dict(without.context_counts) == dict(with_features.context_counts)


def test_single_point_document_does_not_blow_up_scale(qapp) -> None:
    """
    只有一个塔位时包围盒宽高都是 0。按 1e-6 除会把比例推到天文数字，
    屏幕坐标溢出到 int 之外，绘制阶段直接崩。
    """
    tower = MapFeature(
        id="tower",
        name="N1",
        folder="塔位",
        parts=(MapPart(GeometryKind.POINT, (_GUANGYUAN,)),),
    )
    document = MapDocument(
        name="单点", source_format="ovkml", coordinate_note="", features=(tower,)
    )
    result = render_map_image(document, None, ExportOptions(width=400, height=300, basemap=None, show_legend=False, show_scale_bar=False))
    assert result.image.width() == 400
    frame = sheet_frame(400, 300)
    image = result.image.convertToFormat(QImage.Format.Format_RGB32)
    center = image.pixel(frame.left + frame.content_width // 2, frame.top + frame.content_height // 2)
    assert center == QColor("#ffffff").rgb()


def test_sheet_reserves_bottom_band_for_notes(qapp) -> None:
    """下边留给说明和图例，这块应该是白纸，不被线路铺满。"""
    frame = sheet_frame(800, 600)
    assert frame.bottom >= 120
    assert frame.bottom < frame.content_height * 0.4
    result = render_map_image(_document(), None, ExportOptions(width=800, height=600, basemap=None, show_legend=False, show_scale_bar=False))
    image = result.image.convertToFormat(QImage.Format.Format_RGB32)
    paper = QColor("#ffffff").rgb()
    assert image.pixel(image.width() // 3, image.height() - 40) == paper
    assert image.pixel(8, 8) == paper
    border = image.pixelColor(11, image.height() // 2)
    assert border.blue() > border.red() + 20, f"左边框不是蓝色：{border.name()}"


def test_render_is_deterministic(qapp) -> None:
    """同样的输入必须出同样的图，否则"重新导出一遍"就不可信。"""
    options = ExportOptions(width=400, height=300, basemap=None)
    first = render_map_image(_document(), _context(), options).image
    second = render_map_image(_document(), _context(), options).image
    assert first == second


def test_gcj02_grid_tile_is_corrected_but_wgs84_is_not() -> None:
    """
    GCJ-02 网格的瓦片四角纠偏后不再是矩形；WGS84 的必须保持矩形。

    这是纠偏真正生效的最直接证据：如果两套网格给出同样的四角，说明纠偏没跑。
    """
    from fx.features.map.presentation.widgets.tile_layer import tile_world_quad

    wgs = tile_world_quad(6504, 3314, 13, TileGrid.WGS84)
    gcj = tile_world_quad(6504, 3314, 13, TileGrid.GCJ02)
    # WGS84：左上与右上 y 相等
    assert wgs[0][1] == pytest.approx(wgs[1][1], abs=1e-6)
    # GCJ02：纠偏后 y 有差异，说明四边形被拉歪了
    assert abs(gcj[0][1] - gcj[1][1]) > 1.0
    # 纠偏幅度应在几百米量级
    import math

    shift = math.hypot(gcj[0][0] - wgs[0][0], gcj[0][1] - wgs[0][1])
    assert 100.0 < shift < 1500.0, f"纠偏位移 {shift:.0f} m 不在合理范围"


def test_tile_source_clamps_zoom_to_its_range() -> None:
    """超出来源支持范围的级别要夹住，而不是请求回一张灰块。"""
    source = TileSource(
        key="test",
        label="测试",
        url_template="https://example.invalid/{z}/{x}/{y}.png",
        attribution="",
        min_zoom=5,
        max_zoom=17,
    )
    assert source.clamp_zoom(2) == 5
    assert source.clamp_zoom(25) == 17
    assert source.clamp_zoom(12) == 12


def test_esri_source_is_wgs84_and_needs_no_correction() -> None:
    """默认底图必须是 WGS84 网格，否则线路会整体偏几百米。"""
    assert ESRI_WORLD_IMAGERY.grid is TileGrid.WGS84
    assert ESRI_WORLD_IMAGERY.grid.needs_correction is False


def test_missing_tiles_are_reported_when_offline(tmp_path, qapp, monkeypatch) -> None:
    """
    离线且缓存不全时必须报警告，不能静默给出一张大片空白的图。

    这是实际踩到的坑：只缓存了 39 张瓦片，导出时缺 20 张，图上 78% 是底色，
    而 ``warnings`` 是空的——用户会以为那片空白是水面。
    """
    import fx.features.map.infrastructure.map_export.renderer as renderer_module

    empty_cache = tmp_path / "empty-tiles"
    original_fetcher = renderer_module.TileFetcher

    def offline_fetcher(source, *, allow_network=True):
        return original_fetcher(source, cache_root=empty_cache, allow_network=False)

    monkeypatch.setattr(renderer_module, "TileFetcher", offline_fetcher)

    result = render_map_image(
        _document(),
        None,
        ExportOptions(width=600, height=400, basemap=ESRI_WORLD_IMAGERY, allow_network=False),
    )

    assert result.tile_count == 0
    assert result.basemap_missing is True
    assert any("底图" in warning for warning in result.warnings), f"没有底图缺失警告: {result.warnings}"


def _count_pixels(image: QImage, x0: int, y0: int, x1: int, y1: int, match) -> int:
    """统计矩形里满足条件的像素。步长 1，范围都是图内坐标。"""
    count = 0
    for y in range(max(0, y0), min(image.height(), y1)):
        for x in range(max(0, x0), min(image.width(), x1)):
            if match(image.pixelColor(x, y)):
                count += 1
    return count


def test_basemap_tiles_are_drawn_inside_the_map_frame(qapp, monkeypatch) -> None:
    """
    瓦片必须贴进线路内框。

    内框不从整张图的左上角开始。若仍按整图宽高去算，绘制会直接报
    ``_View`` 没有 ``width``，或者把卫星图贴到留白上。
    """
    import fx.features.map.infrastructure.map_export.renderer as renderer_module

    tile = QImage(256, 256, QImage.Format.Format_RGB32)
    tile.fill(QColor("#336699"))

    class _FakeFetcher:
        """不联网，只交回一张已知颜色的瓦片。"""

        def __init__(self, source, *, allow_network: bool = True) -> None:
            self.source = source
            self.allow_network = allow_network

        def load(
            self,
            keys: list[tuple[int, int, int]],
            *,
            should_stop=None,
            on_progress=None,
        ) -> dict[tuple[int, int, int], QImage]:
            del should_stop, on_progress
            if not keys:
                return {}
            return {keys[0]: tile}

    monkeypatch.setattr(renderer_module, "TileFetcher", _FakeFetcher)
    result = render_map_image(
        _document(),
        None,
        ExportOptions(
            width=960,
            height=720,
            basemap=ESRI_WORLD_IMAGERY,
            allow_network=False,
            show_legend=False,
            show_scale_bar=False,
        ),
    )
    assert result.tile_count >= 1
    frame = sheet_frame(960, 720)
    image = result.image

    def _tile_blue(color: QColor) -> bool:
        return color.blue() > color.red() + 20 and color.blue() > 80

    inside = _count_pixels(
        image,
        frame.left,
        frame.top,
        frame.left + frame.content_width,
        frame.top + frame.content_height,
        _tile_blue,
    )
    margin = _count_pixels(image, 0, 0, 8, 8, _tile_blue)
    assert inside > 20, f"内框里没有底图，采样到 {inside} 个瓦片色"
    assert margin == 0, f"瓦片画进了左上留白，有 {margin} 个瓦片色"


def test_legend_line_widths_default_to_one_pixel() -> None:
    """图例里每种线的默认宽度都是 1 像素，不再沿用参考图里更粗的线。"""
    from fx.features.map.infrastructure.map_export.sheet_edit import DEFAULT_LINE_WIDTH, LEGEND_CELLS, default_line_styles

    styles = default_line_styles()
    assert styles
    assert all(style.width == DEFAULT_LINE_WIDTH == 1.0 for style in styles.values())
    assert all(cell.width == 1.0 for cell in LEGEND_CELLS if cell.role == "line")


def test_city_uses_a_star_and_town_uses_a_ring(qapp) -> None:
    """市、县用星，乡镇用圆。位置来自坐标，不靠图例格子去摆。"""
    from fx.features.map.infrastructure.map_export.sheet_edit import place_mark_kind

    assert place_mark_kind(ContextCategory.TOWN, "city") == "star"
    assert place_mark_kind(ContextCategory.TOWN, "county") == "star"
    assert place_mark_kind(ContextCategory.TOWN, "town") == "ring"
    assert place_mark_kind(ContextCategory.VILLAGE, "village") == "ring"
    assert place_mark_kind(ContextCategory.RIVER, "") is None

    city = ContextFeature(
        id="node/city",
        category=ContextCategory.TOWN,
        parts=(MapPart(GeometryKind.POINT, ((105.8500, 32.4380),)),),
        name="广元市",
        place="city",
    )
    town = ContextFeature(
        id="node/town",
        category=ContextCategory.TOWN,
        parts=(MapPart(GeometryKind.POINT, ((105.8600, 32.4410),)),),
        name="昭化镇",
        place="town",
    )
    bundle = ContextBundle(features=(city, town))
    result = render_map_image(
        _document(),
        bundle,
        ExportOptions(width=640, height=480, basemap=None, bake_overlay=False, show_scale_bar=False),
    )
    assert result.facts is not None
    kinds = {place.name: place.kind for place in result.facts.places}
    assert kinds["广元市"] == "star"
    assert kinds["昭化镇"] == "ring"


def test_preview_keeps_linework_out_of_the_basemap(qapp) -> None:
    """预览底图不烘线路。线路、河流、道路和地名留在事实数据里。"""
    result = render_map_image(
        _document(),
        _context(),
        ExportOptions(
            width=640,
            height=480,
            basemap=None,
            sheet_chrome=False,
            bake_overlay=False,
            show_scale_bar=False,
        ),
    )
    assert result.facts is not None
    keys = {line.key for line in result.facts.lines}
    assert "route" in keys
    assert "river" in keys
    assert "highway" in keys
    labels = {line.label for line in result.facts.lines}
    assert "嘉陵江" in labels
    assert "G5" in labels
    assert any(place.kind == "ring" and place.name == "上西坝" for place in result.facts.places)
    frame = sheet_frame(640, 480)

    def _route_red(color: QColor) -> bool:
        return color.red() > 180 and color.green() < 90 and color.blue() < 90

    red = _count_pixels(
        result.image,
        frame.left,
        frame.top,
        frame.left + frame.content_width,
        frame.top + frame.content_height,
        _route_red,
    )
    assert red == 0, f"线路被烘进了底图，有 {red} 个红色像素"


def test_tunnel_segments_are_not_labeled(qapp) -> None:
    """隧道路段不标名称，避免图上堆满「某某隧道」。"""
    tunnel = ContextFeature(
        id="way/tunnel",
        category=ContextCategory.HIGHWAY,
        parts=(MapPart(GeometryKind.LINE, ((105.8460, 32.4320), (105.8680, 32.4440))),),
        name="觉洛隧道",
        tunnel=True,
    )
    named = ContextFeature(
        id="way/road",
        category=ContextCategory.HIGHWAY,
        parts=(MapPart(GeometryKind.LINE, ((105.8410, 32.4380), (105.8750, 32.4430))),),
        name="G5",
    )
    by_name = ContextFeature(
        id="way/named-tunnel",
        category=ContextCategory.ARTERIAL,
        parts=(MapPart(GeometryKind.LINE, ((105.8500, 32.4360), (105.8620, 32.4400))),),
        name="上西坝隧道",
    )
    result = render_map_image(
        _document(),
        ContextBundle(features=(tunnel, named, by_name)),
        ExportOptions(width=640, height=480, basemap=None, bake_overlay=False, show_scale_bar=False),
    )
    assert result.facts is not None
    labels = {line.label for line in result.facts.lines if line.label}
    assert "G5" in labels
    assert "觉洛隧道" not in labels
    assert "上西坝隧道" not in labels


def test_split_context_lines_share_one_name(qapp) -> None:
    """同一条河被拆成多段时只标一次，没有名字的溪流不标。关掉名称开关后也不标。"""
    long_river = ContextFeature(
        id="way/a",
        category=ContextCategory.RIVER,
        parts=(MapPart(GeometryKind.LINE, ((105.8460, 32.4320), (105.8680, 32.4440))),),
        name="嘉陵江",
    )
    short_river = ContextFeature(
        id="way/b",
        category=ContextCategory.RIVER,
        parts=(MapPart(GeometryKind.LINE, ((105.8500, 32.4360), (105.8520, 32.4370))),),
        name="嘉陵江",
    )
    brook = ContextFeature(
        id="way/c",
        category=ContextCategory.STREAM,
        parts=(MapPart(GeometryKind.LINE, ((105.8550, 32.4340), (105.8620, 32.4380))),),
        name="",
    )
    bundle = ContextBundle(features=(long_river, short_river, brook))
    result = render_map_image(
        _document(),
        bundle,
        ExportOptions(width=640, height=480, basemap=None, bake_overlay=False, show_scale_bar=False),
    )
    assert result.facts is not None
    river_labels = [line.label for line in result.facts.lines if line.key == "river" and line.label]
    assert river_labels == ["嘉陵江"]
    labeled = next(line for line in result.facts.lines if line.label == "嘉陵江")
    assert labeled.label_at is not None
    xs = [x for x, _y in next(line.points for line in result.facts.lines if line.label == "嘉陵江")]
    assert labeled.label_at[0] == pytest.approx(min(xs), abs=0.5)

    hidden = render_map_image(
        _document(),
        bundle,
        ExportOptions(
            width=640,
            height=480,
            basemap=None,
            bake_overlay=False,
            show_scale_bar=False,
            draw_feature_labels=False,
        ),
    )
    assert hidden.facts is not None
    assert [line.label for line in hidden.facts.lines if line.key == "river" and line.label] == ["嘉陵江"]
    from fx.features.map.infrastructure.map_export.renderer import _name_visibility

    assert _name_visibility(ExportOptions(draw_feature_labels=False)).line_name_visible("river") is False


def test_line_labels_stay_inside_content_clip(qapp) -> None:
    """县道、土路、河流名称默认靠左，但不能画出线路区被裁掉。"""
    from fx.features.map.presentation.widgets.sheet_preview_canvas import ExportPreviewCanvas
    from fx.features.map.presentation.widgets.sheet_preview_items import FactLabelItem

    arterial = ContextFeature(
        id="way/arterial",
        category=ContextCategory.ARTERIAL,
        parts=(MapPart(GeometryKind.LINE, ((105.8410, 32.4380), (105.8750, 32.4430))),),
        name="县道X123",
    )
    track = ContextFeature(
        id="way/track",
        category=ContextCategory.ROAD,
        parts=(MapPart(GeometryKind.LINE, ((105.8450, 32.4320), (105.8700, 32.4400))),),
        name="上西坝土路",
    )
    river = ContextFeature(
        id="way/river",
        category=ContextCategory.RIVER,
        parts=(MapPart(GeometryKind.LINE, ((105.8450, 32.4300), (105.8600, 32.4460))),),
        name="嘉陵江",
    )
    result = render_map_image(
        _document(),
        ContextBundle(features=(arterial, track, river)),
        ExportOptions(width=640, height=480, basemap=None, bake_overlay=False, show_scale_bar=False),
    )
    assert result.facts is not None
    labels = {line.label for line in result.facts.lines if line.label}
    assert labels >= {"县道X123", "上西坝土路", "嘉陵江"}

    canvas = ExportPreviewCanvas()
    canvas.resize(480, 360)
    canvas.set_sheet(result.image, "", result.facts)
    content_left = float(result.facts.content[0])
    shown = {item.text: item for item in canvas._line_labels if isinstance(item, FactLabelItem)}
    for name in ("县道X123", "上西坝土路", "嘉陵江"):
        assert name in shown
        assert shown[name].pos().x() >= content_left - 0.5


def test_preview_canvas_pans_even_over_line_labels(qapp) -> None:
    """放大后拖线路名称区域也应平移画布；中键同样能拖。"""
    from PySide6.QtCore import QEvent, QPointF, Qt
    from PySide6.QtGui import QMouseEvent

    from fx.features.map.presentation.widgets.sheet_preview_canvas import ExportPreviewCanvas

    result = render_map_image(
        _document(),
        _context(),
        ExportOptions(width=640, height=480, basemap=None, bake_overlay=False, show_scale_bar=False),
    )
    assert result.facts is not None
    canvas = ExportPreviewCanvas()
    canvas.resize(480, 360)
    canvas.set_sheet(result.image, "", result.facts)
    canvas.show()
    qapp.processEvents()
    canvas.zoom_at(QPointF(240, 180), 3.0)
    assert canvas._line_labels
    start = None
    legend_rect = canvas._legend.sceneBoundingRect()
    for label in canvas._line_labels:
        center = label.sceneBoundingRect().center()
        if canvas._legend.isVisible() and legend_rect.contains(center):
            continue
        start = QPointF(canvas.mapFromScene(center))
        break
    assert start is not None
    before = QPointF(canvas._origin)

    def _press(button: Qt.MouseButton, pos: QPointF) -> None:
        canvas.mousePressEvent(
            QMouseEvent(QEvent.Type.MouseButtonPress, pos, button, button, Qt.KeyboardModifier.NoModifier)
        )

    def _move(pos: QPointF, buttons: Qt.MouseButton) -> None:
        canvas.mouseMoveEvent(
            QMouseEvent(
                QEvent.Type.MouseMove,
                pos,
                Qt.MouseButton.NoButton,
                buttons,
                Qt.KeyboardModifier.NoModifier,
            )
        )

    def _release(button: Qt.MouseButton, pos: QPointF) -> None:
        canvas.mouseReleaseEvent(
            QMouseEvent(
                QEvent.Type.MouseButtonRelease,
                pos,
                button,
                Qt.MouseButton.NoButton,
                Qt.KeyboardModifier.NoModifier,
            )
        )

    _press(Qt.MouseButton.LeftButton, start)
    _move(start + QPointF(40, 25), Qt.MouseButton.LeftButton)
    _release(Qt.MouseButton.LeftButton, start + QPointF(40, 25))
    assert (canvas._origin - before).manhattanLength() > 10

    before = QPointF(canvas._origin)
    mid = start + QPointF(10, 10)
    _press(Qt.MouseButton.MiddleButton, mid)
    _move(mid + QPointF(-30, 20), Qt.MouseButton.MiddleButton)
    _release(Qt.MouseButton.MiddleButton, mid + QPointF(-30, 20))
    assert (canvas._origin - before).manhattanLength() > 10


def test_hiding_a_line_kind_removes_it_from_the_export(qapp) -> None:
    """取消勾选河流后，成品里不再画河。事实数据仍保留，方便预览里随时勾回来。"""
    from fx.features.map.infrastructure.map_export.sheet_edit import default_visible_line_keys

    keys = tuple(key for key in default_visible_line_keys() if key != "river")
    style = (("river", "#ff00aa", 8.0),)
    common = dict(
        width=640,
        height=480,
        basemap=None,
        show_legend=False,
        show_scale_bar=False,
        sheet_chrome=False,
        line_styles=style,
    )
    shown = render_map_image(_document(), _context(), ExportOptions(**common))
    hidden = render_map_image(
        _document(),
        _context(),
        ExportOptions(**common, visible_line_keys=keys),
    )
    assert any(line.key == "river" for line in hidden.facts.lines)  # type: ignore[union-attr]
    frame = sheet_frame(640, 480)

    def _magenta(color: QColor) -> bool:
        # 河流样式是 #ff00aa。门槛收紧，避免把红线和蓝线叠出来的过渡色算进去。
        return color.red() > 200 and color.blue() > 140 and color.green() < 40

    with_river = _count_pixels(
        shown.image,
        frame.left,
        frame.top,
        frame.left + frame.content_width,
        frame.top + frame.content_height,
        _magenta,
    )
    without = _count_pixels(
        hidden.image,
        frame.left,
        frame.top,
        frame.left + frame.content_width,
        frame.top + frame.content_height,
        _magenta,
    )
    assert with_river > 0
    assert without == 0, f"取消勾选河流后仍有 {without} 个洋红像素"


def test_line_style_recolors_the_river(qapp) -> None:
    """改河流的颜色只改外观，河还在原来的位置上。"""
    result = render_map_image(
        _document(),
        _context(),
        ExportOptions(
            width=640,
            height=480,
            basemap=None,
            show_legend=False,
            show_scale_bar=False,
            sheet_chrome=False,
            line_styles=(("river", "#ff00aa", 8.0),),
        ),
    )
    frame = sheet_frame(640, 480)

    def _magenta(color: QColor) -> bool:
        # 与隐藏河流的用例同一套颜色判定，只认 #ff00aa 一带。
        return color.red() > 200 and color.blue() > 140 and color.green() < 40

    ink = _count_pixels(
        result.image,
        frame.left,
        frame.top,
        frame.left + frame.content_width,
        frame.top + frame.content_height,
        _magenta,
    )
    assert ink > 0, "改过的河流颜色没有画出来"


def test_preview_canvas_keeps_facts_fixed_and_user_items_editable(qapp) -> None:
    """线路不能拖。设施、文字和线条样式是用户的，换一张底图还在。"""
    from PySide6.QtCore import QPointF
    from PySide6.QtWidgets import QGraphicsItem

    from fx.features.map.presentation.widgets.sheet_preview_canvas import ExportPreviewCanvas

    result = render_map_image(
        _document(),
        _context(),
        ExportOptions(
            width=640,
            height=480,
            basemap=None,
            sheet_chrome=False,
            bake_overlay=False,
            show_scale_bar=False,
        ),
    )
    assert result.facts is not None
    canvas = ExportPreviewCanvas()
    canvas.resize(480, 360)
    canvas.set_sheet(result.image, "", result.facts)
    canvas.show()
    qapp.processEvents()
    assert canvas._fact_root is not None
    office = None
    for y in range(8, 160, 4):
        for x in range(4, 280, 6):
            hit = canvas._legend.hit(QPointF(x, y))
            if hit is not None and hit[0].kind == "office" and hit[1] is True:
                office = hit
                break
        if office is not None:
            break
    assert office is not None and office[0].kind == "office" and office[1] is True
    from fx.features.map.presentation.widgets.sheet_preview_items import FactLabelItem, FactLineItem, PlaceMarkItem

    for item in canvas._fact_root.childItems():
        if isinstance(item, FactLabelItem):
            assert bool(item.flags() & QGraphicsItem.GraphicsItemFlag.ItemIsMovable)
            continue
        assert isinstance(item, (FactLineItem, PlaceMarkItem))
        assert not bool(item.flags() & QGraphicsItem.GraphicsItemFlag.ItemIsMovable)
    canvas.add_text("临时说明")
    left, top, width, height = result.facts.content
    placed = canvas.place_marker("office", QPointF(left + width / 2, top + height / 2))
    assert placed is not None
    canvas.set_line_style("route", "#008800", 6)
    assert canvas.undo.stack.canUndo()
    line_labels = [item for item in canvas._line_labels if item.text]
    assert line_labels
    content_left = result.facts.content[0]
    for item in line_labels:
        # 默认贴左侧，但不能越出线路区，否则会被裁剪框切掉。
        assert item.pos().x() >= content_left
    canvas.set_sheet(result.image, "", result.facts)
    edits = canvas.edits()
    assert any(item.text == "临时说明" for item in edits.texts)
    assert len(edits.markers) == 1
    assert edits.markers[0][0] == "office"
    assert any(key == "route" and color == "#008800" and width == 6 for key, color, width in edits.line_styles)


def test_preview_undo_restores_marker_and_does_not_record_each_pixel(qapp) -> None:
    """撤销能拿回删掉的设施；一次拖动只进栈一笔。"""
    from PySide6.QtCore import QEvent, QPointF, Qt
    from PySide6.QtGui import QKeyEvent

    from fx.features.map.presentation.widgets.sheet_preview_canvas import ExportPreviewCanvas

    result = render_map_image(
        _document(),
        _context(),
        ExportOptions(width=640, height=480, basemap=None, bake_overlay=False, show_scale_bar=False),
    )
    canvas = ExportPreviewCanvas()
    canvas.resize(480, 360)
    canvas.set_sheet(result.image, "", result.facts)
    left, top, width, height = result.facts.content
    marker = canvas.place_marker("office", QPointF(left + width / 2, top + height / 2))
    assert marker is not None
    depth_after_add = canvas.undo.stack.count()
    old = QPointF(marker.pos())
    canvas._move_starts = {id(marker): (marker, QPointF(old), False)}
    marker.setPos(old + QPointF(40, 20))
    canvas._finish_move_tracking()
    assert canvas.undo.stack.count() == depth_after_add + 1
    canvas._move_starts = {id(marker): (marker, QPointF(marker.pos()), True)}
    marker.setPos(marker.pos() + QPointF(5, 5))
    canvas._finish_move_tracking()
    assert canvas.undo.stack.count() == depth_after_add + 2
    canvas.undo.stack.undo()
    canvas.undo.stack.undo()
    assert abs(marker.pos().x() - old.x()) < 0.01
    assert abs(marker.pos().y() - old.y()) < 0.01
    canvas._scene.clearSelection()
    marker.setSelected(True)
    canvas.keyPressEvent(
        QKeyEvent(QEvent.Type.KeyPress, Qt.Key.Key_Delete, Qt.KeyboardModifier.NoModifier)
    )
    assert canvas._user_markers == []
    canvas.undo.stack.undo()
    assert len(canvas._user_markers) == 1


def test_legend_cells_support_add_remove_and_persist_in_edits(qapp) -> None:
    """图例可增删；改动能进 edits，撤销能恢复。"""
    from fx.features.map.infrastructure.map_export.sheet_edit import LEGEND_CELLS, new_custom_legend_cell
    from fx.features.map.presentation.widgets.sheet_preview_canvas import ExportPreviewCanvas

    result = render_map_image(
        _document(),
        None,
        ExportOptions(width=640, height=480, basemap=None, bake_overlay=False, show_scale_bar=False),
    )
    canvas = ExportPreviewCanvas()
    canvas.set_sheet(result.image, "", result.facts)
    assert len(canvas.legend_cells()) == len(LEGEND_CELLS)
    cell = new_custom_legend_cell("marker", "临时材料点", existing=canvas.legend_cells())
    canvas.append_legend_cell(cell)
    assert any(item.label == "临时材料点" for item in canvas.legend_cells())
    assert canvas.edits().legend_cells
    canvas.remove_legend_cell(cell)
    assert all(item.label != "临时材料点" for item in canvas.legend_cells())
    canvas.undo.stack.undo()
    assert any(item.label == "临时材料点" for item in canvas.legend_cells())


def test_sheet_legend_edit_writes_the_shared_session(qapp) -> None:
    """图幅上改图例名称或线型，要写进共用会话，左侧列表读的也是这一份。"""
    from fx.features.map.presentation.sheet_session import MapSheetSession
    from fx.features.map.presentation.widgets.sheet_preview_canvas import ExportPreviewCanvas

    result = render_map_image(
        _document(),
        None,
        ExportOptions(width=640, height=480, basemap=None, bake_overlay=False, show_scale_bar=False),
    )
    session = MapSheetSession("sheet-legend", load_prefs=False)
    canvas = ExportPreviewCanvas()
    canvas.set_sheet(result.image, "", result.facts)
    canvas.bind_session(session)
    canvas.set_legend_symbol("office", "现场项目部", "", record_undo=False)
    canvas.set_line_style("route", "#112233", 3.5, record_undo=False)
    assert session.labels.get("office") == "现场项目部"
    assert session.line_styles.get("route") == ("#112233", 3.5)
    session.deleteLater()


def test_sheet_legend_context_menu_opens_without_crash(qapp, monkeypatch) -> None:
    """图幅上的施工图例右键必须弹出菜单，不能在取屏幕坐标时抛错。"""
    from PySide6.QtCore import QPoint
    from PySide6.QtGui import QContextMenuEvent
    from PySide6.QtWidgets import QMenu

    from fx.features.map.presentation.widgets.sheet_preview_canvas import ExportPreviewCanvas

    result = render_map_image(
        _document(),
        None,
        ExportOptions(width=640, height=480, basemap=None, bake_overlay=False, show_scale_bar=False),
    )
    canvas = ExportPreviewCanvas()
    canvas.resize(640, 480)
    canvas.set_sheet(result.image, "", result.facts)
    canvas.show()
    qapp.processEvents()

    opened: list[list[str]] = []

    def fake_popup(menu: QMenu, pos: QPoint) -> None:
        opened.append([action.text() for action in menu.actions()])
        assert isinstance(pos, QPoint)

    monkeypatch.setattr(canvas, "_popup_menu", fake_popup)
    from PySide6.QtCore import QPointF

    from fx.features.map.infrastructure.map_export.renderer import _legend_geom

    geom = _legend_geom(canvas._image.width(), canvas.legend_cells())
    local = QPointF(geom.pair + geom.pair / 2, geom.title_height + geom.row_height / 2)
    view_pos = canvas.mapFromScene(canvas._legend.mapToScene(local))
    event = QContextMenuEvent(
        QContextMenuEvent.Reason.Mouse,
        view_pos,
        canvas.viewport().mapToGlobal(view_pos),
    )
    canvas.contextMenuEvent(event)
    assert opened, "右键图例后没有弹出菜单"
    assert "添加图例项…" in opened[0]
    assert "编辑名称和图标…" in opened[0]
    canvas.close()


def test_preview_can_delete_fact_line_and_export_skips_it(qapp) -> None:
    """选中线路按 Delete 后，导出不再画这条线。"""
    from PySide6.QtCore import QEvent, Qt
    from PySide6.QtGui import QKeyEvent

    from fx.features.map.presentation.widgets.sheet_preview_canvas import ExportPreviewCanvas
    from fx.features.map.presentation.widgets.sheet_preview_items import FactLineItem

    result = render_map_image(
        _document(),
        _context(),
        ExportOptions(width=640, height=480, basemap=None, bake_overlay=False, show_scale_bar=False),
    )
    assert result.facts is not None
    canvas = ExportPreviewCanvas()
    canvas.set_sheet(result.image, "", result.facts)
    lines = [item for item in canvas._fact_root.childItems() if isinstance(item, FactLineItem)]
    assert lines
    target = lines[0]
    feature_id = target.feature_id
    assert feature_id
    canvas._scene.clearSelection()
    target.setSelected(True)
    canvas.keyPressEvent(QKeyEvent(QEvent.Type.KeyPress, Qt.Key.Key_Delete, Qt.KeyboardModifier.NoModifier))
    remaining = [
        item.feature_id
        for item in canvas._fact_root.childItems()
        if isinstance(item, FactLineItem)
    ]
    assert feature_id not in remaining
    edits = canvas.edits()
    assert feature_id in edits.hidden_feature_ids
    canvas.undo.stack.undo()
    restored = [
        item.feature_id
        for item in canvas._fact_root.childItems()
        if isinstance(item, FactLineItem)
    ]
    assert feature_id in restored
    assert feature_id not in canvas.edits().hidden_feature_ids


def test_sheet_draws_tracked_title_note_and_construction_legend(qapp) -> None:
    """图名在上边，说明在左下，施工图例在右下。三者颜色不能混到同一块留白里。"""
    result = render_map_image(
        _document(),
        None,
        ExportOptions(
            width=960,
            height=720,
            basemap=None,
            show_scale_bar=False,
            title="施工现场平面布置图",
            note_heading="工程简要说明",
            note_body="起于四川省凉山州美姑县觉洛乡，止于乐山市马边县。",
        ),
    )
    image = result.image
    frame = sheet_frame(image.width(), image.height())
    band_top = frame.top + frame.content_height

    def _blue(color: QColor) -> bool:
        return color.blue() > color.red() + 25 and color.blue() > 90 and color.red() < 160

    def _orange(color: QColor) -> bool:
        return color.red() > 160 and color.red() > color.blue() + 80 and 40 < color.green() < 190

    title_ink = _count_pixels(image, 0, 0, image.width(), frame.top, _blue)
    note_ink = _count_pixels(image, 0, band_top, image.width() // 2, image.height(), _orange)
    legend_ink = _count_pixels(image, image.width() // 2, band_top, image.width(), image.height(), _blue)
    assert title_ink > 20, f"上边留白没有蓝色图名，只有 {title_ink} 个像素"
    assert note_ink > 8, f"左下角没有橙色说明标题，只有 {note_ink} 个像素"
    assert legend_ink > 20, f"右下角没有蓝色图例框，只有 {legend_ink} 个像素"


def test_places_survive_when_the_line_query_fails(monkeypatch) -> None:
    """河流查询超时不能把已经取到的村庄一起丢掉，也不能把半成品写进缓存。"""
    from fx.features.map.infrastructure.map_context import overpass as module

    module.reset_endpoint_health()
    written: list[object] = []

    def fake_request(query: str, **_kwargs):
        if 'place"' in query and "waterway" not in query:
            return {
                "elements": [
                    {
                        "type": "node",
                        "id": 1,
                        "lat": 32.44,
                        "lon": 105.85,
                        "tags": {"place": "village", "name": "觉洛乡"},
                    }
                ]
            }
        return None

    monkeypatch.setattr(module, "_request_overpass", fake_request)
    monkeypatch.setattr(module, "_read_cache", lambda _path: None)
    monkeypatch.setattr(module, "_write_cache", lambda *_args, **_kwargs: written.append(True))
    bundle = module.fetch_context((105.8, 32.4, 105.9, 32.5), use_cache=True)
    assert any(feature.name == "觉洛乡" for feature in bundle.features)
    assert "河流或道路" in bundle.attribution
    assert written == []
    module.reset_endpoint_health()
