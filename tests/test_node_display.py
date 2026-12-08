"""节点表格展示文本：大小缩写、类型标签与 UTC → 本地时间。"""

from __future__ import annotations

import re
from datetime import datetime, timezone

from fx.domain.dtos import NodeDTO
from fx.domain.types import NodeKind
from fx.ui.node_display import format_local_datetime, human_size, type_label

_MOMENT = datetime(2026, 5, 1, 12, 30, tzinfo=timezone.utc)


def _node(name: str, *, is_folder: bool = False) -> NodeDTO:
    return NodeDTO(
        id="n1",
        parent_id=None,
        name=name,
        kind=NodeKind.FOLDER if is_folder else NodeKind.FILE,
        order_index=0,
        storage_key=None,
        mime_type=None,
        size_bytes=None,
        extra={},
        created_at=_MOMENT,
        updated_at=_MOMENT,
    )


def test_human_size_units_and_empty() -> None:
    assert human_size(None) == ""
    assert human_size(0) == "0 B"
    assert human_size(1023) == "1023 B"
    assert human_size(1024) == "1.0 KB"
    assert human_size(5 * 1024**4) == "5.0 TB"


def test_type_label_covers_known_and_unknown_extensions() -> None:
    assert type_label(_node("合同", is_folder=True)) == "文件夹"
    assert type_label(_node("报告.docx")) == "Word 文档"
    assert type_label(_node("表.xlsx")) == "Excel"
    assert type_label(_node("线路.ovkml")) == "奥维地图"
    assert type_label(_node("对象.ovobj")) == "奥维对象"
    assert type_label(_node("data.qpX")) == "QPX 文件"
    assert type_label(_node("README")) == "文件"


def test_type_label_marks_cad_drawings() -> None:
    """CAD 图纸要和普通未知扩展名区分开，大小写不敏感。"""
    assert type_label(_node("施工图.dwg")) == "CAD 图纸"
    assert type_label(_node("施工图.DXF")) == "CAD 图纸"
    assert type_label(_node("线路导出.dxf")) == "CAD 图纸"


def test_format_local_datetime_treats_naive_input_as_utc() -> None:
    aware = datetime(2026, 5, 1, 12, 30, tzinfo=timezone.utc)
    naive = datetime(2026, 5, 1, 12, 30)
    assert format_local_datetime(naive) == format_local_datetime(aware)
    assert re.fullmatch(r"\d{4}-\d{2}-\d{2} \d{2}:\d{2}", format_local_datetime(aware))
