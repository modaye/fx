"""跨越封网点位写盘：只用 openpyxl，写盘不占界面线程。"""

from __future__ import annotations

import inspect
import time
from io import BytesIO

from openpyxl import Workbook, load_workbook

from fx.features.crossing_net.domain.crossing_net import POINT_FIELDS, CrossingNetPrefs, CrossingPointKind, XY
from fx.features.crossing_net.application import api as crossing_net_pkg
from fx.features.crossing_net.infrastructure import points_store, xlsx_cells
from fx.features.crossing_net.infrastructure.points_store import (
    build_crossing_point_bytes,
    load_crossing_points,
    save_crossing_point_bytes,
)
from fx.core.vfs.service import ROOT_NODE_ID, VirtualFsService
from fx.features.crossing_net.presentation.point_save_worker import CrossingPointSaveWorker


def _book_with_other_sheets() -> bytes:
    """点位表结构齐全，另附一张计算表，用来确认其它表未被手改。"""
    wb = Workbook()
    ws = wb.active
    ws.title = "跨越封网"
    ws["A1"] = "档号"
    ws["B1"] = "左塔挂点X坐标"
    ws["C1"] = "左塔挂点Y坐标"
    ws["A2"] = "N152-N153"
    calc = wb.create_sheet("计算")
    for row in range(1, 300):
        for col in range(1, 5):
            calc.cell(row=row, column=col, value=row * col)
    out = BytesIO()
    wb.save(out)
    return out.getvalue()


def test_xlsx_cells_has_no_write_api() -> None:
    """写工作簿只走可写库。读表模块不得再暴露改 XML 的入口。"""
    assert not hasattr(xlsx_cells, "CrossingSheetCellPatcher")
    for name in dir(xlsx_cells):
        assert "patch" not in name.lower()
        assert "write" not in name.lower()


def test_points_store_uses_openpyxl_for_writes() -> None:
    """缺表或缺档号行时仍走 openpyxl。已有坐标格可以只改那两格。"""
    source = inspect.getsource(points_store)
    assert "load_workbook" in source
    assert "try_write_existing_point_cells" in source
    assert "zipfile" not in source
    assert "ET." not in source


def test_build_bytes_writes_point_and_keeps_other_sheets() -> None:
    """算出新字节后，坐标落进点位表，其它工作表内容不变。"""
    field = next(item for item in POINT_FIELDS if item.kind == CrossingPointKind.LEFT_TOWER)
    table, saved = build_crossing_point_bytes(
        _book_with_other_sheets(),
        "date.xlsx",
        "N159-N160",
        field.kind,
        XY(855.786, 256.349),
        CrossingNetPrefs(),
    )
    assert table.points[CrossingPointKind.LEFT_TOWER] == XY(855.786, 256.349)
    wb = load_workbook(BytesIO(saved))
    try:
        ws = wb["跨越封网"]
        assert ws["A2"].value == "N152-N153"
        assert ws["A3"].value == "N159-N160"
        assert ws["B3"].value == 855.786
        assert wb["计算"]["D299"].value == 299 * 4
    finally:
        wb.close()


def test_save_round_trips_through_vfs(vfs: VirtualFsService) -> None:
    """落盘后从工作区读回，坐标仍在。"""
    folder = vfs.create_folder(ROOT_NODE_ID, "数据文件")
    book = vfs.create_file(folder.id, "date.xlsx", _book_with_other_sheets())
    field = next(item for item in POINT_FIELDS if item.kind == CrossingPointKind.LEFT_TOWER)
    save_crossing_point_bytes(
        vfs,
        book,
        "N159-N160",
        field.kind,
        XY(855.786, 256.349),
        CrossingNetPrefs(),
    )
    node = vfs.get(book.id)
    assert node is not None
    reloaded = load_crossing_points(vfs, node, "N159-N160", CrossingNetPrefs())
    assert reloaded.points[CrossingPointKind.LEFT_TOWER] == XY(855.786, 256.349)


def test_package_exports_build_bytes() -> None:
    """写盘拆成「算字节 / 写回」两步，包级入口要能拿到算字节那一半。"""
    assert "build_crossing_point_bytes" in crossing_net_pkg.__all__


def test_save_worker_emits_new_bytes(qapp) -> None:  # noqa: ARG001
    """后台线程把新工作簿字节交回主线程，不自己写工作区。"""
    field = next(item for item in POINT_FIELDS if item.kind == CrossingPointKind.LEFT_TOWER)
    worker = CrossingPointSaveWorker(
        _book_with_other_sheets(),
        "date.xlsx",
        "N159-N160",
        field.kind,
        XY(855.786, 256.349),
        CrossingNetPrefs(),
    )
    results: list[tuple[object, bytes]] = []
    worker.finished_ok.connect(lambda table, saved: results.append((table, saved)))
    started = time.perf_counter()
    worker.start()
    assert worker.wait(30_000)
    # 信号回到主线程事件队列，等它派发完再断言。
    qapp.processEvents()
    elapsed_ms = (time.perf_counter() - started) * 1000
    assert results, "线程没有交出结果"
    table, saved = results[0]
    assert table.points[CrossingPointKind.LEFT_TOWER] == XY(855.786, 256.349)
    wb = load_workbook(BytesIO(saved))
    try:
        assert wb["跨越封网"]["B3"].value == 855.786
    finally:
        wb.close()
    assert elapsed_ms < 30_000
