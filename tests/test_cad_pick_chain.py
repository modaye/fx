"""整条拾取链路的开销：找点位表、选读表引擎、捕捉分项。"""

from __future__ import annotations

from io import BytesIO

import pytest
from openpyxl import Workbook

from cad_editor.osnap import ObjectSnap
from cad_editor.view_transform import ViewTransform
from fx.features.crossing_net.infrastructure import scene as crossing_scene
from fx.core.document.excel import reader as excel_reader
from fx.core.document.excel.ooxml import worksheet_declared_row_count
from fx.core.document.excel.service import SpreadsheetService
from fx.core.vfs.service import ROOT_NODE_ID, VirtualFsService


def _wide_short_sheet(columns: int = 40, rows: int = 12) -> bytes:
    """宽而短的表：截行读没有任何可省的，calamine 更快。"""
    wb = Workbook()
    ws = wb.active
    ws.title = "sj"
    for col in range(1, columns + 1):
        ws.cell(row=1, column=col, value=f"列{col}")
    for row in range(2, rows + 1):
        for col in range(1, columns + 1):
            ws.cell(row=row, column=col, value=row * col)
    out = BytesIO()
    wb.save(out)
    return out.getvalue()


def _tall_sheet(rows: int = 5000) -> bytes:
    """很长的表：截行读必须能提前停，openpyxl 更合适。"""
    wb = Workbook()
    ws = wb.active
    ws.title = "sj"
    ws.append(["编号", "数量"])
    for row in range(2, rows + 1):
        ws.append([row, row * 2])
    out = BytesIO()
    wb.save(out)
    return out.getvalue()


def test_declared_row_count_reads_dimension() -> None:
    """从 dimension 声明里读出已用行数。"""
    assert worksheet_declared_row_count(_wide_short_sheet(), "sj") == 12
    assert worksheet_declared_row_count(_tall_sheet(300), "sj") == 300


def test_short_sheet_preview_prefers_calamine(monkeypatch: pytest.MonkeyPatch) -> None:
    """宽而短的表没有可截掉的行，预览不该走 openpyxl。"""
    from fx.core.document.excel.header import clear_excel_header_layout_cache

    clear_excel_header_layout_cache()
    engines: list[str] = []
    real = excel_reader.pd.read_excel

    def spy(*args, **kwargs):  # noqa: ANN002, ANN003
        engines.append(str(kwargs.get("engine")))
        return real(*args, **kwargs)

    monkeypatch.setattr(excel_reader.pd, "read_excel", spy)
    SpreadsheetService().load_sheet_from_bytes(
        _wide_short_sheet(),
        name="book.xlsx",
        sheet_name="sj",
        max_data_rows=200,
    )
    assert engines and engines[0] == "calamine"


def test_tall_sheet_preview_prefers_openpyxl(monkeypatch: pytest.MonkeyPatch) -> None:
    """很长的表截行时要用能提前停的引擎。"""
    from fx.core.document.excel.header import clear_excel_header_layout_cache

    clear_excel_header_layout_cache()
    engines: list[str] = []
    real = excel_reader.pd.read_excel

    def spy(*args, **kwargs):  # noqa: ANN002, ANN003
        engines.append(str(kwargs.get("engine")))
        return real(*args, **kwargs)

    monkeypatch.setattr(excel_reader.pd, "read_excel", spy)
    SpreadsheetService().load_sheet_from_bytes(
        _tall_sheet(5000),
        name="book.xlsx",
        sheet_name="sj",
        max_data_rows=200,
    )
    assert engines and engines[0] == "openpyxl"


def test_workbook_sheet_probe_does_not_open_full_workbook(
    monkeypatch: pytest.MonkeyPatch,
    vfs: VirtualFsService,
) -> None:
    """找点位表时只读 zip 里的表名，不再整本打开工作簿。"""
    folder = vfs.create_folder(ROOT_NODE_ID, "数据文件")
    book = vfs.create_file(folder.id, "date.xlsx", _wide_short_sheet())
    node = vfs.get(book.id)
    assert node is not None

    def boom(*_args, **_kwargs):  # noqa: ANN002, ANN003
        raise AssertionError("不该整本打开工作簿")

    monkeypatch.setattr(crossing_scene, "_open_workbook", boom, raising=False)
    assert crossing_scene._workbook_has_sheet(vfs, node, "sj") is True
    assert crossing_scene._workbook_has_sheet(vfs, node, "跨越封网") is False


class _FakeGroup:
    def __init__(self, segments) -> None:  # noqa: ANN001
        import numpy as np

        self.segments = np.asarray(segments, dtype="<f8").tobytes()

    def __len__(self) -> int:
        return len(self.segments) // 32


class _FakeData:
    def __init__(self, segments) -> None:  # noqa: ANN001
        self.groups = [_FakeGroup(segments)]


def test_endpoint_hit_skips_intersection_work(monkeypatch: pytest.MonkeyPatch) -> None:
    """已经吸到端点时，不再为交点做两两求交。"""
    segments = []
    for index in range(120):
        offset = float(index) * 0.5
        segments.append((0.0, offset, 60.0, offset))
        segments.append((offset, 0.0, offset, 60.0))
    data = _FakeData(segments)
    view = ViewTransform()
    view.center_x = 0.0
    view.center_y = 0.0
    view.scale = 10.0
    snapper = ObjectSnap()
    called: list[int] = []

    def spy(*args, **kwargs):  # noqa: ANN002, ANN003
        called.append(1)
        return []

    monkeypatch.setattr(snapper, "_snap_intersections", spy)
    result = snapper.snap(data, view, 300.0, 300.0, 600, 600)
    assert result is not None
    assert result.kind == "endpoint"
    assert called == []


def test_intersection_search_ignores_far_segments() -> None:
    """交点只在捕捉半径内找，远处线段不参与两两求交。"""
    segments = [(0.0, 0.0, 100.0, 0.0), (50.0, -50.0, 50.0, 50.0)]
    for index in range(200):
        offset = 1000.0 + index
        segments.append((offset, 0.0, offset, 500.0))
    data = _FakeData(segments)
    view = ViewTransform()
    view.center_x = 50.0
    view.center_y = 0.0
    view.scale = 5.0
    snapper = ObjectSnap()
    snapper.enabled = {"intersection"}
    result = snapper.snap(data, view, 300.0, 150.0, 600, 300)
    assert result is not None
    assert result.kind == "intersection"
