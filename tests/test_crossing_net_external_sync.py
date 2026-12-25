"""跨越封网面板：外部改了工作簿后，缓存字节必须作废。

对应用户反馈：在 Excel 里删掉坐标、保存，回到程序里点位仍显示旧值；
再拾取一个点，删除也被覆盖回去。
"""

from __future__ import annotations

from io import BytesIO
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace

import pytest
from openpyxl import Workbook, load_workbook

from fx.features.crossing_net.domain.crossing_net import CrossingNetPrefs, CrossingPointKind, XY
from fx.features.crossing_net.infrastructure.points_store import load_crossing_points, save_crossing_point_bytes
from fx.core.vfs.service import ROOT_NODE_ID, VirtualFsService
from fx.features.crossing_net.presentation.panel import CrossingNetPanel


def _workbook_bytes(*, left_x: float | None = 855.786) -> bytes:
    """点位表：N159-N160 行，左塔挂点可留空模拟用户删除。"""
    wb = Workbook()
    ws = wb.active
    ws.title = "跨越封网"
    ws["A1"] = "档号"
    ws["B1"] = "左塔挂点X坐标"
    ws["C1"] = "左塔挂点Y坐标"
    ws["A2"] = "N159-N160"
    if left_x is not None:
        ws["B2"] = left_x
        ws["C2"] = 256.349
    out = BytesIO()
    wb.save(out)
    return out.getvalue()


def _panel(vfs: VirtualFsService, book_id: str) -> CrossingNetPanel:
    """只装配点位读写需要的那部分面板，不建控件。"""
    from fx.features.crossing_net.domain.crossing_net import CrossingSceneMatch

    context = SimpleNamespace(
        data_workbook=vfs.get(book_id),
        match=CrossingSceneMatch(span_name="N159-N160", matched=True),
        prefs=CrossingNetPrefs(),
    )
    panel = CrossingNetPanel.__new__(CrossingNetPanel)
    panel._vfs = vfs
    panel._context = context
    panel._table = load_crossing_points(
        vfs, vfs.get(book_id), "N159-N160", CrossingNetPrefs()  # type: ignore[arg-type]
    )
    panel._workbook_bytes = vfs.read_file_bytes(book_id)
    panel._point_buttons = {}
    panel._save_worker = None
    panel._pending_saves = []
    return panel


def test_external_delete_is_not_overwritten(vfs: VirtualFsService) -> None:
    """用户在 Excel 删掉坐标后，面板再拾取应基于新字节，不能把删除写回去。"""
    folder = vfs.create_folder(ROOT_NODE_ID, "数据文件")
    book = vfs.create_file(folder.id, "date.xlsx", _workbook_bytes())
    panel = _panel(vfs, book.id)
    assert panel._table.points.get(CrossingPointKind.LEFT_TOWER) is not None

    # 用户在外部删掉 B2/C2 并保存
    vfs.write_file_bytes(book.id, _workbook_bytes(left_x=None))

    # 程序收到外部改动通知
    panel.on_workbook_changed_externally()
    assert panel._workbook_bytes is None, "缓存字节必须作废"
    assert panel._table.points.get(CrossingPointKind.LEFT_TOWER) is None, "按钮应显示已删除"


def test_reload_points_clears_cached_bytes(vfs: VirtualFsService) -> None:
    """重新读点位时，缓存字节同步作废，避免下次写盘用旧内容。"""
    folder = vfs.create_folder(ROOT_NODE_ID, "数据文件")
    book = vfs.create_file(folder.id, "date.xlsx", _workbook_bytes())
    panel = _panel(vfs, book.id)
    panel.reload_points()
    assert panel._workbook_bytes is None


def test_save_after_external_delete_keeps_other_edits(vfs: VirtualFsService) -> None:
    """外部改了别的列后，再拾取只改当前坐标，外部修改不能被旧字节冲掉。"""
    folder = vfs.create_folder(ROOT_NODE_ID, "数据文件")
    book = vfs.create_file(folder.id, "date.xlsx", _workbook_bytes())

    # 用户在 Excel 里把档号改成大写并删掉坐标
    wb = load_workbook(BytesIO(_workbook_bytes(left_x=None)))
    ws = wb["跨越封网"]
    ws["A2"] = "N159-N160"
    ws["B1"] = "左塔挂点X坐标（已改）"
    out = BytesIO()
    wb.save(out)
    wb.close()
    vfs.write_file_bytes(book.id, out.getvalue())

    node = vfs.get(book.id)
    assert node is not None
    table, saved = save_crossing_point_bytes(
        vfs,
        node,
        "N159-N160",
        CrossingPointKind.LEFT_TOWER,
        XY(855.5, 256.1),
        CrossingNetPrefs(),
        cached_bytes=vfs.read_file_bytes(book.id),
    )
    assert table.points[CrossingPointKind.LEFT_TOWER] == XY(855.5, 256.1)
    wb = load_workbook(BytesIO(saved))
    try:
        assert wb["跨越封网"]["B1"].value == "左塔挂点X坐标（已改）"
    finally:
        wb.close()
