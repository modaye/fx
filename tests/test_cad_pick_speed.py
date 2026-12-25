"""跨越封网坐标拾取：密图捕捉要跟上鼠标，缺表时不能整本重开大工作簿。"""

from __future__ import annotations

import time
from io import BytesIO

import numpy as np
from openpyxl import Workbook

from cad_editor.osnap import ObjectSnap
from cad_editor.view_transform import ViewTransform
from fx.features.crossing_net.domain.crossing_net import POINT_FIELDS, CrossingNetPrefs, CrossingPointKind, XY
from fx.features.crossing_net.infrastructure.points_store import _read_points_from_bytes, save_crossing_point_bytes
from fx.core.vfs.service import ROOT_NODE_ID, VirtualFsService


class _FakeGroup:
    def __init__(self, segments: list[tuple[float, float, float, float]]) -> None:
        self.segments = np.asarray(segments, dtype="<f8").tobytes()

    def __len__(self) -> int:
        return len(self.segments) // 32


class _FakeData:
    def __init__(self, segments: list[tuple[float, float, float, float]]) -> None:
        self.groups = [_FakeGroup(segments)]


def _dense_grid(count: int = 80) -> list[tuple[float, float, float, float]]:
    """一片互相交叉的线段，模拟施工图局部。"""
    segments: list[tuple[float, float, float, float]] = []
    for index in range(count):
        offset = float(index)
        segments.append((0.0, offset, float(count), offset))
        segments.append((offset, 0.0, offset, float(count)))
    return segments


def test_dense_snap_stays_interactive() -> None:
    """密交叉线附近做一次捕捉，应在几十毫秒内完成。"""
    data = _FakeData(_dense_grid(80))
    view = ViewTransform()
    view.center_x = 20.0
    view.center_y = 20.0
    view.scale = 8.0
    snapper = ObjectSnap()
    snapper.snap(data, view, 200.0, 160.0, 400, 320)
    started = time.perf_counter()
    result = snapper.snap(data, view, 201.0, 161.0, 400, 320)
    elapsed_ms = (time.perf_counter() - started) * 1000
    assert result is not None
    assert elapsed_ms < 40.0


def _book_without_crossing_sheet() -> bytes:
    wb = Workbook()
    ws = wb.active
    ws.title = "计算"
    ws["A1"] = "很多计算表"
    for row in range(2, 80):
        ws.cell(row=row, column=1, value=row)
    extra = wb.create_sheet("另一张")
    extra["A1"] = "x"
    out = BytesIO()
    wb.save(out)
    return out.getvalue()


def test_missing_crossing_sheet_does_not_need_filename() -> None:
    """点位表不存在时，读点位直接返回空表，不能因为缺文件名崩掉。"""
    table = _read_points_from_bytes(
        _book_without_crossing_sheet(),
        "date.xlsx",
        "N159-N160",
        CrossingNetPrefs(),
    )
    assert table.points == {}


def test_save_point_on_ready_sheet_stays_fast(vfs: VirtualFsService) -> None:
    """档号行已经在时，写入一个坐标走 openpyxl 并写回，回读一致。"""
    wb = Workbook()
    ws = wb.active
    ws.title = "跨越封网"
    ws["A1"] = "档号"
    ws["B1"] = "左塔挂点X坐标"
    ws["C1"] = "左塔挂点Y坐标"
    ws["A2"] = "N159-N160"
    payload = BytesIO()
    wb.save(payload)
    folder = vfs.create_folder(ROOT_NODE_ID, "数据文件")
    book = vfs.create_file(folder.id, "date.xlsx", payload.getvalue())
    field = next(item for item in POINT_FIELDS if item.kind == CrossingPointKind.LEFT_TOWER)
    started = time.perf_counter()
    table, _saved = save_crossing_point_bytes(
        vfs,
        book,
        "N159-N160",
        field.kind,
        XY(855.786, 256.349),
        CrossingNetPrefs(),
    )
    elapsed_ms = (time.perf_counter() - started) * 1000
    assert table.points[CrossingPointKind.LEFT_TOWER].x == 855.786
    assert elapsed_ms < 3000.0
