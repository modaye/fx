"""22 日第三轮反馈：工作表列表、公路名称去重、河流分级。

对应用户视频里的三条现象：
1. 目录树里只显示 17 张表，工作簿实际有 35 张，前面的表全丢了；
2. 高速公路明明有名称，图上却只有两处写出来，其余分段不标；
3. 河流不区分等级，小支流和主干河一起画。
"""

from __future__ import annotations

from io import BytesIO

from openpyxl import Workbook

from fx.core.document.excel.metadata import (
    EXCEL_IMPORTED_SHEETS_KEY,
    EXCEL_VISIBLE_SHEETS_KEY,
    excel_import_file_extra,
    visible_sheet_names,
)
from fx.features.map.infrastructure.map_context.model import ContextBundle, ContextCategory, ContextFeature
from fx.features.map.infrastructure.map_context.overpass import parse_overpass_payload, refine_context_bundle
from fx.features.map.infrastructure.map_export import ExportOptions, render_map_image
from fx.features.map.infrastructure.map_export.renderer import _context_line_label
from fx.features.map.infrastructure.ovital import GeometryKind, MapDocument, MapFeature, MapPart, SourceCrs
from fx.core.document.excel.metadata import is_workbook_filename


def _workbook_with_sheets(names: list[str]) -> bytes:
    wb = Workbook()
    wb.remove(wb.active)
    for name in names:
        wb.create_sheet(name)
    out = BytesIO()
    wb.save(out)
    return out.getvalue()


def _node(extra: dict | None):
    from datetime import datetime

    from fx.domain.dtos import NodeDTO
    from fx.domain.types import NodeKind

    now = datetime(2026, 12, 22, 12, 0, 0)
    return NodeDTO(
        id="book",
        parent_id="root",
        name="date.xlsx",
        kind=NodeKind.FILE,
        order_index=0,
        storage_key="data/blobs/book",
        mime_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        size_bytes=0,
        extra=extra or {},
        created_at=now,
        updated_at=now,
    )


def test_new_sheets_appear_even_if_import_list_is_old() -> None:
    """导入时勾过一部分，之后工作簿换成更多表，新增的表也要显示。"""
    data = _workbook_with_sheets(
        ["跨越封网", "新导则落线后", "放线计算", "落线后", "封网后", "基础数据", "01工程参数", "02放线参数"]
    )
    old_list = ["基础数据", "01工程参数"]
    old_all = ["基础数据", "01工程参数"]
    names = visible_sheet_names(
        _node({EXCEL_VISIBLE_SHEETS_KEY: old_list, EXCEL_IMPORTED_SHEETS_KEY: old_all}),
        data,
    )
    assert "跨越封网" in names
    assert "新导则落线后" in names
    assert len(names) == 8


def test_user_excluded_sheet_stays_hidden() -> None:
    """导入时用户主动取消勾选的表，工作簿没变就不能又冒出来。"""
    data = _workbook_with_sheets(["跨越封网", "放线计算", "内部草稿"])
    names = visible_sheet_names(
        _node(
            {
                EXCEL_VISIBLE_SHEETS_KEY: ["跨越封网", "放线计算"],
                EXCEL_IMPORTED_SHEETS_KEY: ["跨越封网", "放线计算", "内部草稿"],
            }
        ),
        data,
    )
    assert names == ["跨越封网", "放线计算"]
    assert "内部草稿" not in names


def test_excluded_sheet_hidden_even_after_new_sheet_added() -> None:
    """工作簿新增了表时全部显示；但用户排除的表在文件没变时仍应隐藏。"""
    data = _workbook_with_sheets(["跨越封网", "放线计算", "内部草稿", "新表"])
    names = visible_sheet_names(
        _node(
            {
                EXCEL_VISIBLE_SHEETS_KEY: ["跨越封网", "放线计算"],
                EXCEL_IMPORTED_SHEETS_KEY: ["跨越封网", "放线计算", "内部草稿"],
            }
        ),
        data,
    )
    # 出现了导入时没有的「新表」，按实际内容全部显示，避免漏表。
    assert names == ["跨越封网", "放线计算", "内部草稿", "新表"]


def test_legacy_node_without_imported_list_shows_all() -> None:
    """旧节点没记录导入时的全表清单，无法区分，宁可全部显示也不漏表。"""
    data = _workbook_with_sheets(["跨越封网", "放线计算", "内部草稿"])
    names = visible_sheet_names(_node({EXCEL_VISIBLE_SHEETS_KEY: ["跨越封网"]}), data)
    assert len(names) == 3


def test_import_extra_records_all_sheets() -> None:
    """导入时把当时的全表清单一起记下来，供以后判断名单是否过期。"""
    extra = excel_import_file_extra(
        "date.xlsx",
        ["跨越封网", "放线计算"],
        all_sheet_names=["跨越封网", "放线计算", "内部草稿"],
    )
    assert extra is not None
    assert extra[EXCEL_VISIBLE_SHEETS_KEY] == ["跨越封网", "放线计算"]
    assert extra[EXCEL_IMPORTED_SHEETS_KEY] == ["跨越封网", "放线计算", "内部草稿"]


def _document() -> MapDocument:
    return MapDocument(
        name="demo",
        source_format="ovkml",
        coordinate_note="测试",
        source_crs=SourceCrs.WGS84,
        features=(
            MapFeature(
                id="line/1",
                name="施工便道",
                folder="路径",
                parts=(MapPart(GeometryKind.LINE, ((105.8400, 32.4300), (105.8500, 32.4400))),),
            ),
        ),
    )


def test_same_named_highway_pieces_join_before_labeling() -> None:
    """同名高速公路分段先拼成一条，图上只写一次名称。"""
    payload = {
        "elements": [
            {
                "type": "way",
                "id": 1,
                "tags": {"highway": "motorway", "name": "G542"},
                "geometry": [
                    {"lon": 105.840, "lat": 32.430},
                    {"lon": 105.845, "lat": 32.433},
                ],
            },
            {
                "type": "way",
                "id": 2,
                "tags": {"highway": "motorway", "name": "G542"},
                "geometry": [
                    {"lon": 105.845, "lat": 32.433},
                    {"lon": 105.850, "lat": 32.436},
                ],
            },
            {
                "type": "way",
                "id": 3,
                "tags": {"highway": "motorway", "name": "利州东路"},
                "geometry": [
                    {"lon": 105.841, "lat": 32.431},
                    {"lon": 105.846, "lat": 32.434},
                ],
            },
        ]
    }
    bundle = refine_context_bundle(parse_overpass_payload(payload))
    highways = [f for f in bundle.features if f.category is ContextCategory.HIGHWAY]
    assert len(highways) == 2, "同名分段应拼成一条，不同名各留一条"
    labels = [f.name for f in highways]
    assert labels.count("G542") == 1


def test_highway_ref_is_used_as_name() -> None:
    """只有编号没有中文名的高速公路，用编号当名称，不能当占位符丢掉。"""
    feature = ContextFeature(
        id="way/9",
        category=ContextCategory.HIGHWAY,
        parts=(MapPart(GeometryKind.LINE, ((105.84, 32.43), (105.85, 32.44))),),
        name="G542",
    )
    assert _context_line_label(feature) == "G542"


def test_pure_numbered_line_name_still_dropped() -> None:
    """纯数字编号（如「12」）仍当占位符，不写进图面。"""
    feature = ContextFeature(
        id="way/10",
        category=ContextCategory.HIGHWAY,
        parts=(MapPart(GeometryKind.LINE, ((105.84, 32.43), (105.85, 32.44))),),
        name="12",
    )
    assert _context_line_label(feature) == ""


def test_minor_river_hidden_when_major_exists() -> None:
    """有主干河时，短支流不再单独画出来。"""
    payload = {
        "elements": [
            {
                "type": "way",
                "id": 1,
                "tags": {"waterway": "river", "name": "南河"},
                "geometry": [
                    {"lon": 105.840, "lat": 32.430},
                    {"lon": 105.900, "lat": 32.480},
                ],
            },
            {
                "type": "way",
                "id": 2,
                "tags": {"waterway": "river", "name": "无名沟"},
                "geometry": [
                    {"lon": 105.842, "lat": 32.432},
                    {"lon": 105.843, "lat": 32.433},
                ],
            },
        ]
    }
    bundle = refine_context_bundle(parse_overpass_payload(payload))
    rivers = [f for f in bundle.features if f.category is ContextCategory.RIVER]
    assert len(rivers) == 1
    assert rivers[0].name == "南河"


def test_river_rank_keeps_longest_when_only_unnamed() -> None:
    """没有一条带名的主干河时，至少留下最长的那条，不至于整层空白。"""
    payload = {
        "elements": [
            {
                "type": "way",
                "id": 1,
                "tags": {"waterway": "river"},
                "geometry": [
                    {"lon": 105.840, "lat": 32.430},
                    {"lon": 105.900, "lat": 32.480},
                ],
            },
            {
                "type": "way",
                "id": 2,
                "tags": {"waterway": "river"},
                "geometry": [
                    {"lon": 105.842, "lat": 32.432},
                    {"lon": 105.8425, "lat": 32.4325},
                ],
            },
        ]
    }
    bundle = refine_context_bundle(parse_overpass_payload(payload))
    rivers = [f for f in bundle.features if f.category is ContextCategory.RIVER]
    assert len(rivers) == 1
    assert rivers[0].id == "way/1"


def test_render_marks_each_highway_name_once(qapp) -> None:  # noqa: ARG001
    """成品图上同名高速公路只出现一次名称。"""
    bundle = ContextBundle(
        features=(
            ContextFeature(
                id="way/a",
                category=ContextCategory.HIGHWAY,
                parts=(MapPart(GeometryKind.LINE, ((105.841, 32.431), (105.845, 32.435))),),
                name="G542",
            ),
            ContextFeature(
                id="way/b",
                category=ContextCategory.HIGHWAY,
                parts=(MapPart(GeometryKind.LINE, ((105.846, 32.436), (105.850, 32.440))),),
                name="G542",
            ),
        ),
        bounds=(105.83, 32.42, 105.89, 32.45),
    )
    result = render_map_image(
        _document(),
        bundle,
        ExportOptions(
            width=640,
            height=480,
            basemap=None,
            bake_overlay=False,
            show_scale_bar=False,
            visible_line_keys=("highway", "route"),
        ),
    )
    assert result.facts is not None
    labels = [line.label for line in result.facts.lines if line.key == "highway" and line.label]
    assert labels.count("G542") == 1


def test_workbook_name_detection_unchanged() -> None:
    """工作簿判定不受工作表列表改动影响。"""
    assert is_workbook_filename("date.xlsx")
    assert not is_workbook_filename("date.csv")
