"""用户反馈问题的程序化回归：保存进表、捕捉坐标、DXF 右侧面板。

对应用户视频里的三条现象：
1. 拾取保存后，已打开的点位表看不到坐标；
2. 图上拾取没有捕捉标记，坐标也不准；
3. 打开 DXF 后右侧跨越封网面板消失。
"""

from __future__ import annotations

from io import BytesIO
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace

import pytest
from openpyxl import Workbook, load_workbook
from PySide6.QtCore import QObject, QPoint, Qt, Signal
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QMessageBox

from fx.domain.crossing_net import POINT_FIELDS, CrossingNetPrefs, CrossingPointKind, XY
from fx.services.cad import is_available
from fx.services.crossing_net.points_store import load_crossing_points, save_crossing_point
from fx.services.virtual_fs import ROOT_NODE_ID, VirtualFsService
from fx.ui.signals import AppSignals
from fx.ui.tabs.dwg_preview_tab import DwgPreviewTab
from fx.ui.tabs.spreadsheet_tab import SpreadsheetTab
from fx.ui.widgets.crossing_net_panel import CrossingNetPanel


class _ExternalEdits(QObject):
    """表格页只订阅 ``committed``，测试里不必拉起真实外部编辑服务。"""

    committed = Signal(object)


class _FeedbackHost:
    """DWG 页签与表格页共用的最小宿主。"""

    def __init__(self) -> None:
        self.signals = AppSignals()
        self.external_edits = _ExternalEdits()
        self.decoration_refreshes: list[str] = []

    def notify_file_decoration_refresh(self, node_id: str) -> None:
        self.decoration_refreshes.append(node_id)

    def refresh_tree(self) -> None:
        return None


def _user_like_workbook_bytes() -> bytes:
    """按反馈视频里的 date.xlsx 排法：第 1 行表头，第 2 行已有 N159-N160 挂点。"""
    wb = Workbook()
    ws = wb.active
    ws.title = "跨越封网"
    ws["A1"] = "档号"
    ws["B1"] = "图纸比例X"
    ws["C1"] = "图纸比例Y"
    ws["D1"] = "左塔挂点X坐标"
    ws["E1"] = "左塔挂点Y坐标"
    ws["F1"] = "A控制点X坐标"
    ws["G1"] = "A控制点Y坐标"
    ws["A2"] = "N159-N160"
    ws["B2"] = 10000
    ws["C2"] = 1000
    ws["D2"] = 855.786
    ws["E2"] = 256.349
    ws["A3"] = "N152-N153"
    out = BytesIO()
    wb.save(out)
    return out.getvalue()


def _minimal_dxf_bytes() -> bytes:
    """生成可被 cadcore 打开的最小 DXF，端点落在用户挂点附近。"""
    import cadcore

    doc = cadcore.CadDocument.new()
    doc.add_line(855.786, 256.349, 898.0, 220.0)
    doc.add_line(850.0, 240.0, 910.0, 240.0)
    with TemporaryDirectory() as tmp:
        path = Path(tmp) / "N159-N160.dxf"
        doc.save(str(path))
        return path.read_bytes()


def _scene_with_workbook(vfs: VirtualFsService, *, dxf_under_role: bool) -> tuple[str, str]:
    """搭出跨越封网目录，返回 ``(图纸节点 id, 工作簿节点 id)``。"""
    data_folder = vfs.create_folder(ROOT_NODE_ID, "数据文件")
    book = vfs.create_file(data_folder.id, "date.xlsx", _user_like_workbook_bytes())
    scene = vfs.create_folder(ROOT_NODE_ID, "跨越封网")
    span = vfs.create_folder(scene.id, "N159-N160")
    payload = _minimal_dxf_bytes()
    if dxf_under_role:
        source = vfs.create_folder(span.id, "初始")
        drawing = vfs.create_file(source.id, "N159-N160.dxf", payload)
    else:
        drawing = vfs.create_file(span.id, "N159-N160.dxf", payload)
    return drawing.id, book.id


def _wait_dwg_tab(qapp, tab: DwgPreviewTab) -> None:
    from PySide6.QtCore import QElapsedTimer, QEventLoop

    timer = QElapsedTimer()
    timer.start()
    while timer.elapsed() < 20000:
        qapp.processEvents(QEventLoop.ProcessEventsFlag.AllEvents, 20)
        if tab._canvas is not None:  # noqa: SLF001
            return
        worker_done = tab._worker is None and timer.elapsed() > 200  # noqa: SLF001
        if worker_done and tab._stack.currentWidget() is tab._placeholder:  # noqa: SLF001
            raise AssertionError("图纸加载失败，页签停在占位页")
    raise AssertionError("等待图纸加载超时")


def _close_dwg_tab(qapp, tab: DwgPreviewTab) -> None:
    from PySide6.QtCore import QCoreApplication, QEvent

    tab.cleanup()
    QCoreApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete.value)
    qapp.processEvents()


def _column_values(tab: SpreadsheetTab, header_part: str) -> list[str]:
    frame = tab.preview_dataframe()
    matches = [name for name in frame.columns if header_part in str(name)]
    assert matches, f"预览里没有含「{header_part}」的列：{list(frame.columns)}"
    return [str(value) for value in frame[matches[0]].tolist()]


@pytest.fixture(autouse=True)
def _stable_crossing_prefs(monkeypatch: pytest.MonkeyPatch) -> None:
    """测试固定默认场景名，避免本机偏好把目录规则改掉。"""
    prefs = CrossingNetPrefs()
    monkeypatch.setattr(
        "fx.ui.tabs.dwg_preview_tab.read_crossing_net_prefs",
        lambda: prefs,
    )
    monkeypatch.setattr(
        "fx.ui.crossing_net_prefs.read_crossing_net_prefs",
        lambda: prefs,
    )


def test_feedback_save_updates_open_spreadsheet(
    qapp,
    qtbot,
    vfs: VirtualFsService,
) -> None:
    """保存左塔挂点和 A 控制点后，已打开的表格预览应出现新坐标。"""
    drawing_id, book_id = _scene_with_workbook(vfs, dxf_under_role=True)
    host = _FeedbackHost()
    sheet = SpreadsheetTab(
        book_id,
        vfs,
        host,  # type: ignore[arg-type]
        initial_sheet_name="跨越封网",
    )
    sheet.show()
    qtbot.waitUntil(lambda: sheet.has_loaded_rows, timeout=20_000)
    before = _column_values(sheet, "左塔挂点X")
    assert any("855.786" in value for value in before)

    tab = DwgPreviewTab(drawing_id, vfs, host)  # type: ignore[arg-type]
    try:
        assert tab._crossing_panel is not None  # noqa: SLF001
        _wait_dwg_tab(qapp, tab)
        panel = tab._crossing_panel  # noqa: SLF001
        assert isinstance(panel, CrossingNetPanel)
        panel._save_picked_point(  # noqa: SLF001
            _field(CrossingPointKind.LEFT_TOWER),
            XY(855.744763, 256.376712),
        )
        panel._save_picked_point(  # noqa: SLF001
            _field(CrossingPointKind.CONTROL_A),
            XY(898.0, 220.0),
        )
        qtbot.waitUntil(
            lambda: any("855.744763" in value for value in _column_values(sheet, "左塔挂点X")),
            timeout=20_000,
        )
        control_values = _column_values(sheet, "A控制点X")
        assert any("898" in value for value in control_values)
    finally:
        _close_dwg_tab(qapp, tab)
        sheet.close()

    stored = load_crossing_points(
        vfs,
        vfs.get(book_id),  # type: ignore[arg-type]
        "N159-N160",
        CrossingNetPrefs(),
    )
    assert stored.points[CrossingPointKind.LEFT_TOWER] == XY(855.744763, 256.376712)
    assert stored.points[CrossingPointKind.CONTROL_A] == XY(898.0, 220.0)

    raw = vfs.read_file_bytes(book_id)
    wb = load_workbook(BytesIO(raw))
    ws = wb["跨越封网"]
    assert ws["A2"].value == "N159-N160"
    assert ws["D2"].value == pytest.approx(855.744763)
    assert ws["F2"].value == pytest.approx(898.0)
    assert ws["A3"].value == "N152-N153"
    wb.close()


@pytest.mark.skipif(not is_available(), reason="cadcore 不可用")
def test_feedback_pick_button_saves_snapped_point_to_open_sheet(
    qapp,
    qtbot,
    vfs: VirtualFsService,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """点「左塔挂点」后在图上捕捉保存，已打开的表格应出现新坐标。"""
    monkeypatch.setattr(
        QMessageBox,
        "question",
        lambda *args, **kwargs: QMessageBox.StandardButton.Yes,
    )
    drawing_id, book_id = _scene_with_workbook(vfs, dxf_under_role=True)
    host = _FeedbackHost()
    sheet = SpreadsheetTab(
        book_id,
        vfs,
        host,  # type: ignore[arg-type]
        initial_sheet_name="跨越封网",
    )
    sheet.show()
    qtbot.waitUntil(lambda: sheet.has_loaded_rows, timeout=20_000)

    tab = DwgPreviewTab(drawing_id, vfs, host)  # type: ignore[arg-type]
    tab.resize(1100, 700)
    tab.show()
    try:
        _wait_dwg_tab(qapp, tab)
        panel = tab._crossing_panel  # noqa: SLF001
        canvas = tab._canvas  # noqa: SLF001
        assert panel is not None
        assert canvas is not None
        canvas.zoom_to_extents("cluster")
        qapp.processEvents()

        button = panel._point_buttons[CrossingPointKind.LEFT_TOWER]  # noqa: SLF001
        button.click()
        qapp.processEvents()
        viewport = canvas.viewport
        assert viewport.host_pick_active

        sx, sy = viewport._view.world_to_screen(  # noqa: SLF001
            898.0,
            220.0,
            viewport.width(),
            viewport.height(),
        )
        click = QPoint(int(round(sx + 3)), int(round(sy + 2)))
        viewport.mouseMoveEvent(_mouse_event(click, press=False))
        qapp.processEvents()
        assert viewport._snap_marker is not None  # noqa: SLF001
        viewport.mousePressEvent(_mouse_event(click, press=True))
        qapp.processEvents()

        qtbot.waitUntil(
            lambda: any(value.startswith("898") for value in _column_values(sheet, "左塔挂点X")),
            timeout=20_000,
        )
        stored = load_crossing_points(
            vfs,
            vfs.get(book_id),  # type: ignore[arg-type]
            "N159-N160",
            CrossingNetPrefs(),
        )
        point = stored.points[CrossingPointKind.LEFT_TOWER]
        assert point.x == pytest.approx(898.0, abs=1e-6)
        assert point.y == pytest.approx(220.0, abs=1e-6)
        assert "✓" in button.text()
        coord_line = button.text().split("\n")[-1]
        assert coord_line.startswith("898")
        assert button.width() >= button.fontMetrics().horizontalAdvance(coord_line)
    finally:
        _close_dwg_tab(qapp, tab)
        sheet.close()


def test_feedback_save_writes_existing_span_row(vfs: VirtualFsService) -> None:
    """保存应覆盖已有 N159-N160 行，而不是另起一行。"""
    folder = vfs.create_folder(ROOT_NODE_ID, "数据文件")
    book = vfs.create_file(folder.id, "date.xlsx", _user_like_workbook_bytes())
    table = save_crossing_point(
        vfs,
        book,
        "N159-N160",
        CrossingPointKind.LEFT_TOWER,
        XY(855.744763, 256.376712),
        CrossingNetPrefs(),
    )
    assert table.row_1based == 2
    assert table.points[CrossingPointKind.LEFT_TOWER].x == pytest.approx(855.744763)


@pytest.mark.skipif(not is_available(), reason="cadcore 不可用")
def test_feedback_host_pick_snaps_to_endpoint(qapp) -> None:
    """宿主拾取靠近端点时应吸到精确坐标，并留下捕捉标记。"""
    from cad_editor import CadCanvas

    import cadcore

    doc = cadcore.CadDocument.new()
    doc.add_line(855.786, 256.349, 898.0, 220.0)
    canvas = CadCanvas(with_palette=False)
    canvas.resize(800, 600)
    canvas.show()
    canvas.set_document(doc)
    qapp.processEvents()
    canvas.zoom_to_extents("cluster")
    qapp.processEvents()

    viewport = canvas.viewport
    sx, sy = viewport._view.world_to_screen(  # noqa: SLF001
        855.786,
        256.349,
        viewport.width(),
        viewport.height(),
    )
    click = QPoint(int(round(sx + 3)), int(round(sy + 2)))

    viewport.mouseMoveEvent(_mouse_event(click, press=False))
    assert viewport._snap_marker is None  # noqa: SLF001

    picked: list[tuple[float, float, str]] = []
    viewport.point_picked.connect(lambda x, y, kind: picked.append((x, y, kind)))
    from fx.ui.dialogs.crossing_net_pick_dialog import CrossingNetPointPicker

    picker = CrossingNetPointPicker(canvas)
    picker.start()
    qapp.processEvents()
    assert viewport.host_pick_active

    # offscreen 下 QTest.mouseMove 不一定进 mouseMoveEvent，直接投递移动与按下。
    viewport.mouseMoveEvent(_mouse_event(click, press=False))
    qapp.processEvents()
    assert viewport._snap_marker is not None  # noqa: SLF001
    assert viewport._snap_marker.kind == "endpoint"  # noqa: SLF001

    viewport.mousePressEvent(_mouse_event(click, press=True))
    qapp.processEvents()
    picker.stop()
    assert picked, "宿主拾取没有回传坐标"
    x, y, kind = picked[0]
    assert kind == "endpoint"
    assert x == pytest.approx(855.786, abs=1e-6)
    assert y == pytest.approx(256.349, abs=1e-6)

    raw_x, raw_y = viewport._view.screen_to_world(  # noqa: SLF001
        click.x(),
        click.y(),
        viewport.width(),
        viewport.height(),
    )
    assert abs(raw_x - 855.786) > 1e-4 or abs(raw_y - 256.349) > 1e-4
    from fx.services.cad.service import release_cad_canvas

    release_cad_canvas(canvas)


@pytest.mark.skipif(not is_available(), reason="cadcore 不可用")
def test_feedback_demo_workspace_dxf_keeps_panel(qapp, vfs: VirtualFsService) -> None:
    """用当前演示工作区的真实 DXF 与点位表，确认右侧面板仍在。"""
    demo_root = Path(r"F:\ai20260401\fx\.fx\workspaces\0c4fee0f-12ed-44fe-9584-12fbdc72ce84")
    dxf_blob = demo_root / "data" / "blobs" / "91edadf3-92c5-47a7-a9d7-25fea35f7a3b"
    xlsx_blob = demo_root / "data" / "blobs" / "a9af4b07-f660-4685-bead-10a908b9503e"
    if not dxf_blob.is_file() or not xlsx_blob.is_file():
        pytest.skip("演示工作区图纸或点位表不在")

    data_folder = vfs.create_folder(ROOT_NODE_ID, "数据文件")
    vfs.create_file(data_folder.id, "封网点位.xlsx", xlsx_blob.read_bytes())
    scene = vfs.create_folder(ROOT_NODE_ID, "跨越封网")
    span = vfs.create_folder(scene.id, "N159-N160")
    source = vfs.create_folder(span.id, "初始")
    drawing = vfs.create_file(source.id, "N159-N160.dxf", dxf_blob.read_bytes())

    host = _FeedbackHost()
    tab = DwgPreviewTab(drawing.id, vfs, host)  # type: ignore[arg-type]
    try:
        assert tab._crossing_panel is not None  # noqa: SLF001
        _wait_dwg_tab(qapp, tab)
        panel = tab._crossing_panel  # noqa: SLF001
        assert panel is not None
        hang = panel._point_buttons[CrossingPointKind.LEFT_TOWER].text()  # noqa: SLF001
        assert "左塔挂点" in hang
        assert "0.000" in hang
        assert "45.000" in hang
    finally:
        _close_dwg_tab(qapp, tab)


@pytest.mark.skipif(not is_available(), reason="cadcore 不可用")
def test_feedback_dxf_keeps_right_panel_when_path_matches(
    qapp,
    vfs: VirtualFsService,
) -> None:
    """路径为「跨越封网 / 档号 / 初始 / 图纸.dxf」时，右侧面板应留下。"""
    drawing_id, _book_id = _scene_with_workbook(vfs, dxf_under_role=True)
    host = _FeedbackHost()
    tab = DwgPreviewTab(drawing_id, vfs, host)  # type: ignore[arg-type]
    try:
        assert tab._crossing_panel is not None  # noqa: SLF001
        assert tab._scene_hint is None  # noqa: SLF001
        _wait_dwg_tab(qapp, tab)
        assert tab._crossing_panel is not None  # noqa: SLF001
        assert tab._canvas is not None  # noqa: SLF001
    finally:
        _close_dwg_tab(qapp, tab)


@pytest.mark.skipif(not is_available(), reason="cadcore 不可用")
def test_feedback_dxf_without_role_folder_shows_hint(
    qapp,
    vfs: VirtualFsService,
) -> None:
    """DXF 直接放在档号目录下时没有专用面板，但要给出路径提示。"""
    drawing_id, _book_id = _scene_with_workbook(vfs, dxf_under_role=False)
    host = _FeedbackHost()
    tab = DwgPreviewTab(drawing_id, vfs, host)  # type: ignore[arg-type]
    try:
        assert tab._crossing_panel is None  # noqa: SLF001
        assert tab._scene_hint is not None  # noqa: SLF001
        hint = tab._scene_hint.text()  # noqa: SLF001
        assert "跨越封网" in hint
        assert "初始" in hint or "档号" in hint
    finally:
        _close_dwg_tab(qapp, tab)


def _field(kind: CrossingPointKind):
    """按点位种类取字段定义。"""
    return next(field for field in POINT_FIELDS if field.kind == kind)


def _mouse_event(pos: QPoint, *, press: bool):
    """构造视口鼠标事件，供空闲态移动检查捕捉标记。"""
    from PySide6.QtCore import QEvent, QPointF
    from PySide6.QtGui import QMouseEvent, QPointingDevice

    kind = QEvent.Type.MouseButtonPress if press else QEvent.Type.MouseMove
    button = Qt.MouseButton.LeftButton if press else Qt.MouseButton.NoButton
    buttons = Qt.MouseButton.LeftButton if press else Qt.MouseButton.NoButton
    local = QPointF(pos)
    return QMouseEvent(
        kind,
        local,
        local,
        button,
        buttons,
        Qt.KeyboardModifier.NoModifier,
        QPointingDevice.primaryPointingDevice(),
    )
