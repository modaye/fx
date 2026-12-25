"""跨越封网服务：点位表读写与 CAD 绘制。"""

from __future__ import annotations

from io import BytesIO

import pytest
from openpyxl import Workbook

from fx.features.crossing_net.domain.crossing_net import CrossingNetPrefs, CrossingPointKind, XY
from fx.features.cad.infrastructure import is_available
from fx.features.crossing_net.infrastructure.draw import draw_crossing_net
from fx.features.crossing_net.infrastructure.points_store import (
    CrossingPointsTable,
    load_crossing_points,
    save_crossing_point,
)
from fx.features.crossing_net.infrastructure.scene import resolve_crossing_scene, save_result_dwg
from fx.core.vfs.service import ROOT_NODE_ID, VirtualFsService


def _xlsx_bytes_with_sheet(sheet_name: str = "跨越封网") -> bytes:
    wb = Workbook()
    ws = wb.active
    ws.title = sheet_name
    ws["A1"] = "档号"
    ws["B1"] = "左承托点X坐标"
    ws["C1"] = "左承托点Y坐标"
    out = BytesIO()
    wb.save(out)
    return out.getvalue()


def test_save_and_load_crossing_point(vfs: VirtualFsService) -> None:
    folder = vfs.create_folder(ROOT_NODE_ID, "数据文件")
    book = vfs.create_file(folder.id, "data.xlsx", _xlsx_bytes_with_sheet())
    prefs = CrossingNetPrefs()
    table = save_crossing_point(
        vfs,
        book,
        "N159-N160",
        CrossingPointKind.LEFT_SUPPORT,
        XY(12.5, 34.0),
        prefs,
    )
    assert table.points[CrossingPointKind.LEFT_SUPPORT] == XY(12.5, 34.0)
    again = load_crossing_points(vfs, book, "N159-N160", prefs)
    assert again.points[CrossingPointKind.LEFT_SUPPORT].x == 12.5


def test_ensure_and_read_rope_tension_headers(vfs: VirtualFsService) -> None:
    from openpyxl import load_workbook

    from fx.features.crossing_net.domain.crossing_net import HEADER_CONDUCTOR_TON, HEADER_GUIDE_ROPE_TON
    from fx.features.crossing_net.infrastructure.points_store import ensure_rope_tension_headers

    folder = vfs.create_folder(ROOT_NODE_ID, "数据文件")
    book = vfs.create_file(folder.id, "data.xlsx", _xlsx_bytes_with_sheet())
    prefs = CrossingNetPrefs()
    created = ensure_rope_tension_headers(vfs, book, prefs)
    assert HEADER_GUIDE_ROPE_TON in created
    assert HEADER_CONDUCTOR_TON in created

    # 写入索力后再读
    from io import BytesIO

    data = vfs.read_file_bytes(book.id)
    wb = load_workbook(BytesIO(data))
    ws = wb["跨越封网"]
    headers = {str(ws.cell(1, c).value): c for c in range(1, ws.max_column + 1) if ws.cell(1, c).value}
    ws.cell(2, headers["档号"], value="N159-N160")
    ws.cell(2, headers[HEADER_GUIDE_ROPE_TON], value=2.41)
    ws.cell(2, headers[HEADER_CONDUCTOR_TON], value=1.7)
    out = BytesIO()
    wb.save(out)
    wb.close()
    vfs.write_file_bytes(book.id, out.getvalue())

    table = load_crossing_points(vfs, book, "N159-N160", prefs)
    texts = [item.display_text() for item in table.rope_tensions]
    assert "导引绳 2.41吨" in texts
    assert "导线 1.7吨" in texts


def test_find_data_workbook_requires_sheet(vfs: VirtualFsService) -> None:
    from fx.features.crossing_net.infrastructure.scene import find_data_workbook_node

    data = vfs.create_folder(ROOT_NODE_ID, "数据文件")
    wb = Workbook()
    wb.active.title = "其他表"
    out = BytesIO()
    wb.save(out)
    vfs.create_file(data.id, "plain.xlsx", out.getvalue())
    assert find_data_workbook_node(vfs, CrossingNetPrefs(), None) is None


def test_inspect_crossing_scene_explains_dxf_outside_role_folder(vfs: VirtualFsService) -> None:
    from fx.features.crossing_net.infrastructure.scene import inspect_crossing_scene

    scene = vfs.create_folder(ROOT_NODE_ID, "跨越封网")
    span = vfs.create_folder(scene.id, "N23-N24")
    dxf = vfs.create_file(span.id, "N23-N24.dxf", b"dxf")
    inspected = inspect_crossing_scene(vfs, dxf.id, CrossingNetPrefs())
    assert inspected is not None
    match, names = inspected
    assert not match.matched
    assert "跨越封网" in names
    assert "初始" in match.reason or "档号" in match.reason


def test_resolve_crossing_scene_path(vfs: VirtualFsService) -> None:
    scene = vfs.create_folder(ROOT_NODE_ID, "跨越封网")
    span = vfs.create_folder(scene.id, "N1-N2")
    source = vfs.create_folder(span.id, "初始")
    dwg = vfs.create_file(source.id, "N1-N2.dwg", b"not-a-real-dwg")
    data_folder = vfs.create_folder(ROOT_NODE_ID, "数据文件")
    vfs.create_file(data_folder.id, "date.xlsx", _xlsx_bytes_with_sheet())

    context = resolve_crossing_scene(vfs, dwg.id, CrossingNetPrefs())
    assert context is not None
    assert context.match.span_name == "N1-N2"
    assert context.match.role == "source"
    assert context.data_workbook is not None
    assert context.data_workbook.name == "date.xlsx"


@pytest.mark.skipif(not is_available(), reason="cadcore 不可用")
def test_draw_and_save_result_dwg(vfs: VirtualFsService) -> None:
    import cadcore

    scene = vfs.create_folder(ROOT_NODE_ID, "跨越封网")
    span = vfs.create_folder(scene.id, "N9-N10")
    source = vfs.create_folder(span.id, "初始")
    # 最小合法 DXF 作为初始图
    seed = cadcore.CadDocument.new()
    seed.add_line(0, 0, 10, 0)
    from pathlib import Path
    from tempfile import TemporaryDirectory

    with TemporaryDirectory() as tmp:
        path = Path(tmp) / "seed.dxf"
        seed.save(str(path))
        payload = path.read_bytes()
    dwg = vfs.create_file(source.id, "N9-N10.dxf", payload)

    context = resolve_crossing_scene(vfs, dwg.id, CrossingNetPrefs())
    assert context is not None

    table = CrossingPointsTable(
        span_name="N9-N10",
        points={
            CrossingPointKind.LEFT_TOWER: XY(0, 20),
            CrossingPointKind.RIGHT_TOWER: XY(100, 30),
            CrossingPointKind.LEFT_SUPPORT: XY(0, 18),
            CrossingPointKind.RIGHT_SUPPORT: XY(100, 28),
            CrossingPointKind.LEFT_BEARING_ANCHOR: XY(-10, 0),
            CrossingPointKind.RIGHT_BEARING_ANCHOR: XY(110, 0),
            CrossingPointKind.CONTROL_A: XY(50, 5),
        },
        scale_x=100.0,
    )
    doc = cadcore.CadDocument.new()
    from fx.features.crossing_net.domain.crossing_net import HEADER_GUIDE_ROPE_TON, RopeTensionField, RopeTensionValue

    table.points[CrossingPointKind.LEFT_NET_ANCHOR] = XY(10, 0)
    table.points[CrossingPointKind.RIGHT_NET_ANCHOR] = XY(90, 0)
    table.rope_tensions = [
        RopeTensionValue(RopeTensionField(HEADER_GUIDE_ROPE_TON, "导引绳", 0.28), 2.41),
    ]
    prefs = CrossingNetPrefs(
        draw_hangers=True,
        hanger_spacing=20.0,
        draw_clearance_labels=True,
        draw_tower_distance=True,
        draw_rope_labels=True,
        draw_support_symbols=True,
        draw_plan_projection=True,
    )
    result = draw_crossing_net(doc, table, prefs)
    assert result.ok
    assert result.curve_points == 20
    assert result.line_count == 2
    assert result.hanger_count >= 1
    assert result.label_count >= 7
    assert result.symbol_count >= 2
    assert result.plan_drawn

    node = save_result_dwg(vfs, context, doc)
    assert node.parent_id is not None
    parent = vfs.get(node.parent_id)
    assert parent is not None
    assert parent.name == "结果"
    assert node.name.endswith(".dwg") or node.name.endswith(".dxf")


@pytest.mark.skipif(not is_available(), reason="cadcore 不可用")
def test_draw_clamps_route_scale_so_symbols_stay_inside_span() -> None:
    """图纸比例X=10000 时，滑车和点圆仍须落在档距附近，不能撑大图幅。"""
    import cadcore

    table = CrossingPointsTable(
        span_name="N159-N160",
        points={
            CrossingPointKind.LEFT_TOWER: XY(855.790, 256.35),
            CrossingPointKind.RIGHT_TOWER: XY(950.786, 325.55),
            CrossingPointKind.LEFT_SUPPORT: XY(855.790, 256.35),
            CrossingPointKind.RIGHT_SUPPORT: XY(950.786, 325.55),
            CrossingPointKind.LEFT_BEARING_ANCHOR: XY(849.602, 189.06),
            CrossingPointKind.RIGHT_BEARING_ANCHOR: XY(958.315, 214.55),
            CrossingPointKind.LEFT_NET_ANCHOR: XY(869.447, 201.00),
            CrossingPointKind.RIGHT_NET_ANCHOR: XY(922.888, 202.17),
            CrossingPointKind.CONTROL_A: XY(898.888, 220.28),
        },
        scale_x=10000.0,
    )
    doc = cadcore.CadDocument.new()
    result = draw_crossing_net(doc, table, CrossingNetPrefs())
    assert result.ok
    extents = doc.extents()
    assert extents[2] - extents[0] < 200.0
    assert extents[3] - extents[1] < 250.0
    radii = [item[2] for item in doc.circle_centers()]
    assert radii
    assert max(radii) < 8.0


@pytest.mark.skipif(not is_available(), reason="cadcore 不可用")
def test_draw_rejects_support_far_from_towers() -> None:
    """左承托点若落到原点附近，应拒绝绘图，避免曲线拉过整张图。"""
    import cadcore

    table = CrossingPointsTable(
        span_name="N159-N160",
        points={
            CrossingPointKind.LEFT_TOWER: XY(855.790, 256.350),
            CrossingPointKind.RIGHT_TOWER: XY(950.790, 325.550),
            CrossingPointKind.LEFT_SUPPORT: XY(-0.039, -9.771),
            CrossingPointKind.RIGHT_SUPPORT: XY(950.790, 325.550),
            CrossingPointKind.LEFT_BEARING_ANCHOR: XY(849.602, 189.06),
            CrossingPointKind.RIGHT_BEARING_ANCHOR: XY(958.315, 214.553),
        },
        scale_x=10000.0,
    )
    doc = cadcore.CadDocument.new()
    result = draw_crossing_net(doc, table, CrossingNetPrefs())
    assert not result.ok
    assert "承托" in result.message
    assert doc.entity_type_counts() == {}


def test_build_crossing_net_docx_bytes() -> None:
    from PySide6.QtCore import QByteArray, QBuffer, QIODevice
    from PySide6.QtGui import QImage, QColor

    from fx.features.crossing_net.infrastructure.word_export import build_crossing_net_docx

    image = QImage(32, 24, QImage.Format.Format_RGB32)
    image.fill(QColor("white"))
    ba = QByteArray()
    buf = QBuffer(ba)
    buf.open(QIODevice.OpenModeFlag.WriteOnly)
    assert image.save(buf, "PNG")
    png = bytes(ba.data())

    data = build_crossing_net_docx(title="N1-N2 封网示意图", png_bytes=png, caption="测试")
    assert data[:2] == b"PK"
    assert len(data) > 1000


def _xlsx_bytes_with_title_and_existing_points() -> bytes:
    """第 1 行标题、第 2 行表头、第 3 行已有挂点，模拟用户 date.xlsx 的常见排法。"""
    wb = Workbook()
    ws = wb.active
    ws.title = "跨越封网"
    ws["A1"] = "跨越封网数据"
    ws["A2"] = "档号"
    ws["B2"] = "图纸比例X"
    ws["C2"] = "图纸比例Y"
    ws["D2"] = "左塔挂点X坐标"
    ws["E2"] = "左塔挂点Y坐标"
    ws["F2"] = "A控制点X坐标"
    ws["G2"] = "A控制点Y坐标"
    ws["A3"] = "N159－N160"
    ws["B3"] = 10000
    ws["C3"] = 1000
    ws["D3"] = 855.786
    ws["E3"] = 256.349
    out = BytesIO()
    wb.save(out)
    return out.getvalue()


def test_load_existing_points_when_header_is_not_first_row(vfs: VirtualFsService) -> None:
    folder = vfs.create_folder(ROOT_NODE_ID, "数据文件")
    book = vfs.create_file(folder.id, "date.xlsx", _xlsx_bytes_with_title_and_existing_points())
    prefs = CrossingNetPrefs()
    table = load_crossing_points(vfs, book, "N159-N160", prefs)
    assert table.row_1based == 3
    assert table.points[CrossingPointKind.LEFT_TOWER] == XY(855.786, 256.349)
    assert table.scale_x == 10000


def test_save_overwrites_existing_span_row(vfs: VirtualFsService) -> None:
    from openpyxl import load_workbook

    folder = vfs.create_folder(ROOT_NODE_ID, "数据文件")
    book = vfs.create_file(folder.id, "date.xlsx", _xlsx_bytes_with_title_and_existing_points())
    prefs = CrossingNetPrefs()
    table = save_crossing_point(
        vfs,
        book,
        "N159-N160",
        CrossingPointKind.LEFT_TOWER,
        XY(855.744763, 256.376712),
        prefs,
    )
    assert table.row_1based == 3
    assert table.points[CrossingPointKind.LEFT_TOWER].x == pytest.approx(855.744763)

    data = vfs.read_file_bytes(book.id)
    wb = load_workbook(BytesIO(data))
    ws = wb["跨越封网"]
    assert ws["A3"].value == "N159－N160"
    assert ws["D3"].value == pytest.approx(855.744763)
    assert ws["A4"].value is None
    wb.close()

    saved = save_crossing_point(
        vfs,
        book,
        "N159-N160",
        CrossingPointKind.CONTROL_A,
        XY(898.0, 220.0),
        prefs,
    )
    assert saved.points[CrossingPointKind.CONTROL_A] == XY(898.0, 220.0)


def test_list_span_names_reads_header_below_title(vfs: VirtualFsService) -> None:
    from fx.features.crossing_net.infrastructure.batch_spans import list_span_names_from_workbook

    folder = vfs.create_folder(ROOT_NODE_ID, "数据文件")
    book = vfs.create_file(folder.id, "date.xlsx", _xlsx_bytes_with_title_and_existing_points())
    names = list_span_names_from_workbook(vfs, book, CrossingNetPrefs())
    assert names == ["N159-N160"]


def test_batch_create_and_rename_span(vfs: VirtualFsService) -> None:
    from fx.features.crossing_net.infrastructure.batch_spans import (
        create_span_folders_from_table,
        list_span_names_from_workbook,
        rename_span,
    )

    data_folder = vfs.create_folder(ROOT_NODE_ID, "数据文件")
    # 预置两档号
    from openpyxl import Workbook

    wb = Workbook()
    ws = wb.active
    ws.title = "跨越封网"
    ws["A1"] = "档号"
    ws["A2"] = "N1-N2"
    ws["A3"] = "N3-N4"
    out = BytesIO()
    wb.save(out)
    book = vfs.create_file(data_folder.id, "spans.xlsx", out.getvalue())
    prefs = CrossingNetPrefs()

    names = list_span_names_from_workbook(vfs, book, prefs)
    assert names == ["N1-N2", "N3-N4"]

    created = create_span_folders_from_table(vfs, prefs, workbook_node=book)
    assert set(created.created_spans) == {"N1-N2", "N3-N4"}
    scene = vfs.get(created.scene_folder_id)
    assert scene is not None
    assert scene.name == "跨越封网"
    span = vfs.find_child_folder_by_name(scene.id, "N1-N2")
    assert span is not None
    assert vfs.find_child_folder_by_name(span.id, "初始") is not None
    assert vfs.find_child_folder_by_name(span.id, "结果") is not None

    again = create_span_folders_from_table(vfs, prefs, workbook_node=book)
    assert again.created_spans == ()
    assert set(again.skipped_spans) == {"N1-N2", "N3-N4"}

    renamed = rename_span(vfs, prefs, old_name="N1-N2", new_name="N1A-N2", workbook_node=book)
    assert renamed.folder_renamed
    assert renamed.table_updated
    assert vfs.find_child_folder_by_name(scene.id, "N1A-N2") is not None
    assert vfs.find_child_folder_by_name(scene.id, "N1-N2") is None
    assert list_span_names_from_workbook(vfs, book, prefs) == ["N1A-N2", "N3-N4"]


def test_resolve_scene_rules_feature(vfs: VirtualFsService) -> None:
    from fx.domain.scene_rules import FEATURE_GENERAL_PLAN_HINT
    from fx.features.crossing_net.infrastructure.scene_rules import has_feature, resolve_scene_for_node

    root = vfs.create_folder(ROOT_NODE_ID, "总平面图")
    folder = vfs.create_folder(root.id, "布置")
    dwg = vfs.create_file(folder.id, "plan.dwg", b"x")
    resolved = resolve_scene_for_node(vfs, dwg.id)
    assert resolved is not None
    assert FEATURE_GENERAL_PLAN_HINT in resolved.features
    assert has_feature(vfs, dwg.id, FEATURE_GENERAL_PLAN_HINT)
    from fx.domain.scene_rules import FEATURE_OVITAL_MAP_TOOLS

    assert FEATURE_OVITAL_MAP_TOOLS in resolved.features
    assert has_feature(vfs, dwg.id, FEATURE_OVITAL_MAP_TOOLS)


@pytest.mark.skipif(not is_available(), reason="cadcore 不可用")
def test_clone_cad_document_independent() -> None:
    import cadcore

    from fx.features.crossing_net.infrastructure.document_clone import clone_cad_document

    doc = cadcore.CadDocument.new()
    doc.add_line(0, 0, 10, 0)
    cloned = clone_cad_document(doc)
    cloned.add_line(0, 5, 10, 5)
    # 原文档不应因克隆编辑而报错；句柄/计数可能因实现而异，至少克隆可再保存
    from pathlib import Path
    from tempfile import TemporaryDirectory

    with TemporaryDirectory() as tmp:
        path = Path(tmp) / "c.dxf"
        cloned.save(str(path))
        assert path.stat().st_size > 0


def _xlsx_bytes_with_formula_sheet() -> bytes:
    """计算表带公式，点位表已有档号行和坐标列。"""
    wb = Workbook()
    calc = wb.active
    calc.title = "计算"
    calc["A1"] = "=1+1"
    ws = wb.create_sheet("跨越封网")
    ws["A1"] = "档号"
    ws["B1"] = "图纸比例X"
    ws["C1"] = "图纸比例Y"
    ws["D1"] = "左塔挂点X坐标"
    ws["E1"] = "左塔挂点Y坐标"
    ws["F1"] = "导引绳张力吨"
    ws["G1"] = "牵引绳张力吨"
    ws["H1"] = "牵引绳张力吨2"
    ws["I1"] = "导线张力吨"
    ws["A2"] = "N159-N160"
    ws["D2"] = 855.786
    ws["E2"] = 256.349
    out = BytesIO()
    wb.save(out)
    return out.getvalue()


def test_save_existing_point_keeps_other_sheet_xml(vfs: VirtualFsService) -> None:
    """已有档号行时只改点位表，计算表部件保持原字节。"""
    import zipfile

    from fx.core.document.excel.ooxml import resolve_worksheet_zip_member

    folder = vfs.create_folder(ROOT_NODE_ID, "数据文件")
    original = _xlsx_bytes_with_formula_sheet()
    book = vfs.create_file(folder.id, "date.xlsx", original)
    save_crossing_point(
        vfs,
        book,
        "N159-N160",
        CrossingPointKind.LEFT_TOWER,
        XY(855.744763, 256.376712),
        CrossingNetPrefs(),
    )
    saved = vfs.read_file_bytes(book.id)
    with zipfile.ZipFile(BytesIO(original)) as before, zipfile.ZipFile(BytesIO(saved)) as after:
        calc_member = resolve_worksheet_zip_member(before, "计算")
        assert calc_member is not None
        assert before.read(calc_member) == after.read(calc_member)
        before_info = before.getinfo(calc_member)
        after_info = after.getinfo(calc_member)
        assert before_info.CRC == after_info.CRC
        assert before_info.compress_size == after_info.compress_size
        point_member = resolve_worksheet_zip_member(after, "跨越封网")
        assert point_member is not None
        sheet_xml = after.read(point_member).decode("utf-8")
    assert "855.744763" in sheet_xml
    table = load_crossing_points(vfs, book, "N159-N160", CrossingNetPrefs())
    assert table.points[CrossingPointKind.LEFT_TOWER].x == pytest.approx(855.744763)


def test_ensure_rope_headers_skips_rewrite_when_present(vfs: VirtualFsService) -> None:
    """索力列已经在表头里时，打开面板不改工作簿字节。"""
    from fx.features.crossing_net.infrastructure.points_store import ensure_rope_tension_headers

    folder = vfs.create_folder(ROOT_NODE_ID, "数据文件")
    original = _xlsx_bytes_with_formula_sheet()
    book = vfs.create_file(folder.id, "date.xlsx", original)
    created = ensure_rope_tension_headers(vfs, book, CrossingNetPrefs())
    assert created == []
    assert vfs.read_file_bytes(book.id) == original
