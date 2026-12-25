"""跨越封网 P2 对抗性真实探测：建档/改名边界、设置同步、绘图开关。"""

from __future__ import annotations

from io import BytesIO
from pathlib import Path
from tempfile import TemporaryDirectory

import pytest
from openpyxl import Workbook
from PySide6.QtWidgets import QApplication

from fx.features.crossing_net.domain.crossing_net import CrossingNetPrefs, CrossingPointKind, XY
from fx.domain.scene_rules import FEATURE_GENERAL_PLAN_HINT, RULE_CROSSING_NET
from fx.features.cad.infrastructure import is_available
from fx.features.crossing_net.infrastructure.batch_spans import (
    create_span_folders_from_table,
    list_span_names_from_workbook,
    rename_span,
)
from fx.features.crossing_net.infrastructure.draw import draw_crossing_net
from fx.features.crossing_net.infrastructure.points_store import CrossingPointsTable
from fx.features.crossing_net.infrastructure.scene_rules import has_feature
from fx.core.vfs.service import ROOT_NODE_ID, VirtualFsService
from fx.features.crossing_net.presentation.prefs import (
    read_crossing_net_prefs,
    read_scene_rules,
    write_crossing_net_prefs,
)


def _qapp() -> QApplication:
    app = QApplication.instance()
    if app is None:
        app = QApplication([])
    return app  # type: ignore[return-value]


def _book_bytes(span_names: list[str], *, sheet: str = "跨越封网") -> bytes:
    wb = Workbook()
    ws = wb.active
    ws.title = sheet
    ws["A1"] = "档号"
    for index, name in enumerate(span_names, start=2):
        ws.cell(index, 1, name)
    out = BytesIO()
    wb.save(out)
    return out.getvalue()


def test_batch_empty_and_rename_edges(vfs: VirtualFsService) -> None:
    data = vfs.create_folder(ROOT_NODE_ID, "数据文件")
    prefs = CrossingNetPrefs()

    empty = vfs.create_file(data.id, "empty.xlsx", _book_bytes([]))
    result = create_span_folders_from_table(vfs, prefs, workbook_node=empty)
    assert result.created_spans == ()
    assert result.skipped_spans == ()

    book = vfs.create_file(data.id, "two.xlsx", _book_bytes(["A-B", "C-D"]))
    create_span_folders_from_table(vfs, prefs, workbook_node=book)

    with pytest.raises(ValueError, match="已存在"):
        rename_span(vfs, prefs, old_name="A-B", new_name="C-D", workbook_node=book)

    with pytest.raises(ValueError, match="不能为空"):
        rename_span(vfs, prefs, old_name="", new_name="X", workbook_node=book)

    same = rename_span(vfs, prefs, old_name="A-B", new_name="A-B", workbook_node=book)
    assert not same.folder_renamed
    assert not same.table_updated

    only_table = vfs.create_file(data.id, "only.xlsx", _book_bytes(["T1-T2"]))
    renamed = rename_span(
        vfs,
        prefs,
        old_name="T1-T2",
        new_name="T9-T9",
        workbook_node=only_table,
    )
    assert renamed.table_updated
    assert not renamed.folder_renamed
    assert list_span_names_from_workbook(vfs, only_table, prefs) == ["T9-T9"]


def test_prefs_sync_scene_rule_folder_name(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    _qapp()
    # 隔离 QSettings，避免污染用户配置
    monkeypatch.setenv("QT_QPA_PLATFORM", "offscreen")
    from PySide6.QtCore import QSettings

    QSettings.setPath(QSettings.Format.IniFormat, QSettings.Scope.UserScope, str(tmp_path))
    QSettings.setDefaultFormat(QSettings.Format.IniFormat)

    prefs = CrossingNetPrefs(scene_folder_name="封网施工", draw_plan_projection=False)
    write_crossing_net_prefs(prefs)
    back = read_crossing_net_prefs()
    assert back.scene_folder_name == "封网施工"
    assert back.draw_plan_projection is False
    rules = read_scene_rules()
    crossing = next(r for r in rules if r.rule_id == RULE_CROSSING_NET)
    assert crossing.folder_name == "封网施工"


def test_general_plan_feature_hit(vfs: VirtualFsService) -> None:
    root = vfs.create_folder(ROOT_NODE_ID, "总平面图")
    folder = vfs.create_folder(root.id, "布置")
    dwg = vfs.create_file(folder.id, "a.dwg", b"x")
    assert has_feature(vfs, dwg.id, FEATURE_GENERAL_PLAN_HINT)


@pytest.mark.skipif(not is_available(), reason="cadcore 不可用")
def test_draw_symbol_and_plan_toggles() -> None:
    import cadcore

    table = CrossingPointsTable(
        span_name="X",
        points={
            CrossingPointKind.LEFT_TOWER: XY(0, 20),
            CrossingPointKind.RIGHT_TOWER: XY(100, 30),
            CrossingPointKind.LEFT_SUPPORT: XY(0, 18),
            CrossingPointKind.RIGHT_SUPPORT: XY(100, 28),
            CrossingPointKind.LEFT_BEARING_ANCHOR: XY(-10, 0),
            CrossingPointKind.RIGHT_BEARING_ANCHOR: XY(110, 0),
            CrossingPointKind.LEFT_NET_ANCHOR: XY(10, 0),
            CrossingPointKind.RIGHT_NET_ANCHOR: XY(90, 0),
            CrossingPointKind.CONTROL_A: XY(50, 5),
        },
        scale_x=100.0,
    )
    on = draw_crossing_net(
        cadcore.CadDocument.new(),
        table,
        CrossingNetPrefs(hanger_spacing=25.0),
    )
    assert on.ok
    assert on.symbol_count >= 2
    assert on.plan_drawn

    off = draw_crossing_net(
        cadcore.CadDocument.new(),
        table,
        CrossingNetPrefs(
            hanger_spacing=25.0,
            draw_support_symbols=False,
            draw_plan_projection=False,
        ),
    )
    assert off.symbol_count == 0
    assert not off.plan_drawn

    with TemporaryDirectory() as tmp:
        path = Path(tmp) / "out.dxf"
        doc = cadcore.CadDocument.new()
        draw_crossing_net(doc, table, CrossingNetPrefs(hanger_spacing=25.0))
        doc.save(str(path))
        assert path.stat().st_size > 0


def test_settings_dialog_constructs_with_vfs(vfs: VirtualFsService) -> None:
    _qapp()
    from fx.features.crossing_net.presentation.settings_dialog import CrossingNetSettingsDialog
    from fx.features.crossing_net.presentation.span_rename_dialog import CrossingNetSpanRenameDialog

    changed = {"n": 0}

    dialog = CrossingNetSettingsDialog(
        vfs=vfs,
        on_structure_changed=lambda: changed.__setitem__("n", changed["n"] + 1),
    )
    assert dialog.windowTitle() == "跨越封网设置"
    rename = CrossingNetSpanRenameDialog(old_name="N1-N2")
    assert rename.old_name() == "N1-N2"

    # 设置入口必须传 model.vfs()（服务），不能传未调用的方法
    data = vfs.create_folder(ROOT_NODE_ID, "数据文件")
    book = vfs.create_file(data.id, "spans.xlsx", _book_bytes(["P1-P2"]))
    prefs = CrossingNetPrefs()
    result = create_span_folders_from_table(vfs, prefs, workbook_node=book)
    assert "P1-P2" in result.created_spans
    dialog._notify_structure_changed()
    assert changed["n"] == 1


def test_vfs_tree_model_vfs_is_callable(vfs: VirtualFsService) -> None:
    """回归：settings_actions 曾误用 model.vfs 未调用，导致批量建档崩溃。"""
    from fx.ui.tree_model import VfsTreeModel

    model = VfsTreeModel(vfs)
    service = model.vfs()
    assert service is vfs
    with pytest.raises(Exception):
        # 误把方法当服务传入会在读写时失败
        create_span_folders_from_table(model.vfs, CrossingNetPrefs())  # type: ignore[arg-type]
