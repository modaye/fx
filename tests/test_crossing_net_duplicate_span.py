"""重复档号：同名多行时取真正有坐标的那一行。

对应用户更新后的 date.xlsx：``N159-N160`` 在第 2 行和第 9 行各出现一次，
第 2 行有完整坐标、第 9 行是空的。只按"第一个匹配行"读，
以后数据挪到第 9 行就会读成空值并提示未找到点位。
"""

from __future__ import annotations

from io import BytesIO

from openpyxl import Workbook

from fx.features.crossing_net.domain.crossing_net import CrossingNetPrefs, CrossingPointKind, XY
from fx.features.crossing_net.infrastructure.points_store import _read_points_from_bytes, build_crossing_point_bytes
from fx.features.crossing_net.infrastructure.xlsx_cells import CrossingWorkbookView


def _book(rows: list[tuple[str, float | None, float | None]]) -> bytes:
    """构造点位表。每行 ``(档号, 左塔X, 左塔Y)``，坐标可留空。"""
    wb = Workbook()
    ws = wb.active
    ws.title = "跨越封网"
    ws["A1"] = "档号"
    ws["B1"] = "左塔挂点X坐标"
    ws["C1"] = "左塔挂点Y坐标"
    for index, (span, x, y) in enumerate(rows, start=2):
        ws.cell(row=index, column=1, value=span)
        if x is not None:
            ws.cell(row=index, column=2, value=x)
        if y is not None:
            ws.cell(row=index, column=3, value=y)
    out = BytesIO()
    wb.save(out)
    return out.getvalue()


def test_first_row_with_data_is_used() -> None:
    """首行有坐标时就用首行，与原来行为一致。"""
    data = _book([("N159-N160", 855.79, 256.35), ("N159-N160", None, None)])
    table = _read_points_from_bytes(data, "date.xlsx", "N159-N160", CrossingNetPrefs())
    assert table.points[CrossingPointKind.LEFT_TOWER] == XY(855.79, 256.35)
    assert table.row_1based == 2


def test_empty_first_row_falls_through_to_next() -> None:
    """首行同名档号是空的，继续往后找到真正有坐标的那一行。"""
    data = _book([("N159-N160", None, None), ("N159-N160", 855.79, 256.35)])
    table = _read_points_from_bytes(data, "date.xlsx", "N159-N160", CrossingNetPrefs())
    assert table.points[CrossingPointKind.LEFT_TOWER] == XY(855.79, 256.35)
    assert table.row_1based == 3


def test_all_duplicate_rows_empty_returns_empty_table() -> None:
    """同名行全都空时返回空点位，不报错。"""
    data = _book([("N159-N160", None, None), ("N159-N160", None, None)])
    table = _read_points_from_bytes(data, "date.xlsx", "N159-N160", CrossingNetPrefs())
    assert table.points == {}
    assert table.row_1based is None


def test_other_spans_unaffected() -> None:
    """其它档号照常读取，不受重复行逻辑影响。"""
    data = _book(
        [
            ("N159-N160", 855.79, 256.35),
            ("N159-N160", None, None),
            ("N152-N153", 100.5, 200.5),
        ]
    )
    other = _read_points_from_bytes(data, "date.xlsx", "N152-N153", CrossingNetPrefs())
    assert other.points[CrossingPointKind.LEFT_TOWER] == XY(100.5, 200.5)
    assert other.row_1based == 4


def test_missing_span_returns_empty() -> None:
    """完全没有这个档号时返回空表。"""
    data = _book([("N159-N160", 855.79, 256.35)])
    table = _read_points_from_bytes(data, "date.xlsx", "N999-N1000", CrossingNetPrefs())
    assert table.points == {}


def test_view_exposes_all_matching_rows() -> None:
    """视图能列出同名档号的所有行，供上层挑有数据的那行。"""
    data = _book([("N159-N160", 855.79, 256.35), ("N159-N160", None, None)])
    view = CrossingWorkbookView(data).open_sheet("跨越封网")
    assert view is not None
    layout = view.layout(CrossingNetPrefs())
    span_col = layout.column("档号")
    assert span_col is not None
    rows = view.find_span_rows(layout, span_col, "N159-N160")
    assert rows == [2, 3]


def test_write_lands_on_the_row_that_already_has_points() -> None:
    """首行同名档号是空的时，新坐标要写进已有数据的那一行。"""
    data = _book([("N159-N160", None, None), ("N159-N160", 855.79, 256.35)])
    table, saved = build_crossing_point_bytes(
        data,
        "date.xlsx",
        "N159-N160",
        CrossingPointKind.LEFT_TOWER,
        XY(869.447, 201.004),
        CrossingNetPrefs(),
    )
    assert table.row_1based == 3
    assert table.points[CrossingPointKind.LEFT_TOWER] == XY(869.447, 201.004)
    reread = _read_points_from_bytes(saved, "date.xlsx", "N159-N160", CrossingNetPrefs())
    assert reread.points[CrossingPointKind.LEFT_TOWER] == XY(869.447, 201.004)


def test_row_with_only_tension_counts_as_data() -> None:
    """只有索力、没有点位坐标的行也是有效行，不能被当成空行跳过。"""
    from openpyxl import load_workbook

    data = _book([("N159-N160", None, None)])
    wb = load_workbook(BytesIO(data))
    ws = wb["跨越封网"]
    ws["D1"] = "导引绳张力吨"
    ws["D2"] = 2.41
    out = BytesIO()
    wb.save(out)
    wb.close()

    table = _read_points_from_bytes(out.getvalue(), "date.xlsx", "N159-N160", CrossingNetPrefs())
    assert table.row_1based == 2
    assert any("导引绳" in item.display_text() for item in table.rope_tensions)
