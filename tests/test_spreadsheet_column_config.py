"""表格列配置控制器：读写节点 ``extra``、隐藏列与自适应列宽默认值。

控制器只依赖 :class:`ColumnConfigHost` 契约，所以这里用假宿主 + 真实 Qt 表格验证行为，
再把 ``SpreadsheetTab`` 是否仍满足契约单独测一遍（改名会在测试期失败，而不是运行期静默失效）。
"""

from __future__ import annotations

import pandas as pd
import pytest
from PySide6.QtCore import QEventLoop, QSortFilterProxyModel, QTimer
from PySide6.QtWidgets import QTableView

from fx.services.virtual_fs import ROOT_NODE_ID, VirtualFsService
from fx.ui.models.dataframe_table_model import DataFrameTableModel
from fx.ui.qt_lifetime import is_alive
from fx.ui.tabs.spreadsheet_columns import (
    ColumnConfigHost,
    SpreadsheetColumnConfigController,
    auto_column_width_heuristic_ok,
)
from fx.ui.tabs.spreadsheet_tab import SpreadsheetTab

_COLUMN_KEY = "spreadsheet_column_config"


class _FakeSheet:
    """只实现列配置控制器需要的表格页上下文。"""

    def __init__(self, vfs: VirtualFsService, node_id: str, file_format: str, sheet: str) -> None:
        self._vfs = vfs
        self.node_id = node_id
        self.file_format = file_format
        self.current_sheet_name = sheet
        self.generation_refreshes = 0
        self.chrome_refreshes = 0

    @property
    def vfs(self) -> VirtualFsService:
        return self._vfs

    def refresh_generation_actions(self) -> None:
        self.generation_refreshes += 1

    def refresh_row_header_chrome(self) -> None:
        self.chrome_refreshes += 1


@pytest.fixture
def node_xlsx(vfs: VirtualFsService):
    folder = vfs.create_folder(ROOT_NODE_ID, "数据")
    return vfs.create_file(folder.id, "报表.xlsx", b"x")


@pytest.fixture
def node_csv(vfs: VirtualFsService):
    folder = vfs.create_folder(ROOT_NODE_ID, "数据")
    return vfs.create_file(folder.id, "数据.csv", b"a,b,c\n1,2,3\n")


def _make_controller(
    vfs: VirtualFsService,
    node_id: str,
    file_format: str,
    sheet: str,
    columns: list[str],
    qtbot,
):
    model = DataFrameTableModel(read_only=True)
    model.set_dataframe(pd.DataFrame({c: [1] for c in columns}))
    table = QTableView()
    qtbot.addWidget(table)
    proxy = QSortFilterProxyModel(table)
    proxy.setSourceModel(model)
    table.setModel(proxy)
    host = _FakeSheet(vfs, node_id, file_format, sheet)
    return SpreadsheetColumnConfigController(host, table, model, proxy), host, table


def test_spreadsheet_tab_satisfies_column_config_host() -> None:
    missing = [name for name in ColumnConfigHost.__protocol_attrs__ if not hasattr(SpreadsheetTab, name)]
    assert missing == []


def test_workbook_config_is_bucketed_by_sheet_and_restored(vfs, node_xlsx, qtbot) -> None:  # noqa: ANN001
    ctl, host, table = _make_controller(vfs, node_xlsx.id, ".xlsx", "甲表", ["A", "B", "C"], qtbot)
    ctl.save_patch(["A", "C"], ["A"])
    cfg = vfs.get(node_xlsx.id).extra[_COLUMN_KEY]
    assert cfg["sheets"]["甲表"] == {"visible_columns": ["A", "C"], "autofit_columns": ["A"]}
    assert "visible_columns" not in cfg

    ctl.load_from_extra()
    qtbot.wait(10)
    assert ctl.visible_columns == {"A", "C"}
    assert ctl.autofit_columns == {"A"}
    assert not table.isColumnHidden(0)
    assert table.isColumnHidden(1)
    assert not table.isColumnHidden(2)
    assert host.generation_refreshes == 1


def test_other_sheet_without_saved_bucket_shows_all_columns(vfs, node_xlsx, qtbot) -> None:  # noqa: ANN001
    ctl, _, _ = _make_controller(vfs, node_xlsx.id, ".xlsx", "甲表", ["A", "B", "C"], qtbot)
    ctl.save_patch(["A"], ["A"])
    other, _, other_table = _make_controller(vfs, node_xlsx.id, ".xlsx", "乙表", ["A", "B", "C"], qtbot)
    other.load_from_extra()
    qtbot.wait(10)
    assert other.visible_columns == {"A", "B", "C"}
    assert other.autofit_columns == {"A", "B", "C"}
    assert not any(other_table.isColumnHidden(i) for i in range(3))


def test_legacy_flat_config_is_reused_when_columns_intersect(vfs, node_xlsx, qtbot) -> None:  # noqa: ANN001
    vfs.merge_node_extra(
        node_xlsx.id,
        {_COLUMN_KEY: {"visible_columns": ["B"], "autofit_columns": ["B"]}},
    )
    ctl, _, table = _make_controller(vfs, node_xlsx.id, ".xlsx", "甲表", ["A", "B", "C"], qtbot)
    ctl.load_from_extra()
    qtbot.wait(10)
    assert ctl.visible_columns == {"B"}
    assert table.isColumnHidden(0)
    assert not table.isColumnHidden(1)


def test_flat_config_without_shared_columns_is_ignored(vfs, node_xlsx, qtbot) -> None:  # noqa: ANN001
    vfs.merge_node_extra(node_xlsx.id, {_COLUMN_KEY: {"visible_columns": ["旧列"]}})
    ctl, _, _ = _make_controller(vfs, node_xlsx.id, ".xlsx", "甲表", ["A", "B"], qtbot)
    ctl.load_from_extra()
    qtbot.wait(10)
    assert ctl.visible_columns == {"A", "B"}
    assert ctl.autofit_columns == {"A", "B"}


def test_non_workbook_stores_one_flat_config(vfs, node_csv, qtbot) -> None:  # noqa: ANN001
    ctl, _, _ = _make_controller(vfs, node_csv.id, ".csv", "", ["A", "B", "C"], qtbot)
    ctl.save_patch(["A", "B"], ["B", "C"])
    assert vfs.get(node_csv.id).extra[_COLUMN_KEY] == {
        "visible_columns": ["A", "B"],
        "autofit_columns": ["B"],
    }


def test_apply_drops_autofit_columns_that_are_hidden(vfs, node_csv, qtbot) -> None:  # noqa: ANN001
    ctl, _, table = _make_controller(vfs, node_csv.id, ".csv", "", ["A", "B", "C"], qtbot)
    ctl.apply(["A", "B"], ["A", "C"])
    qtbot.wait(10)
    assert ctl.visible_columns == {"A", "B"}
    assert ctl.autofit_columns == {"A"}
    assert table.isColumnHidden(2)
    assert ctl.visible_count == 2


def test_empty_visible_selection_falls_back_to_all_columns(vfs, node_csv, qtbot) -> None:  # noqa: ANN001
    ctl, _, table = _make_controller(vfs, node_csv.id, ".csv", "", ["A", "B"], qtbot)
    ctl.apply([], [])
    qtbot.wait(10)
    assert ctl.visible_columns == {"A", "B"}
    assert not any(table.isColumnHidden(i) for i in range(2))


def test_default_autofit_covers_first_five_visible_columns(vfs, node_csv, qtbot) -> None:  # noqa: ANN001
    columns = [f"C{i}" for i in range(8)]
    ctl, _, _ = _make_controller(vfs, node_csv.id, ".csv", "", columns, qtbot)
    assert ctl.default_autofit_column_names(columns) == ["C0", "C1", "C2", "C3", "C4"]
    assert ctl.dialog_visible_columns(columns) == columns
    assert ctl.dialog_autofit_columns(columns, columns[:2]) == ["C0", "C1"]


def test_dialog_reflects_saved_state(vfs, node_xlsx, qtbot) -> None:  # noqa: ANN001
    ctl, _, _ = _make_controller(vfs, node_xlsx.id, ".xlsx", "甲表", ["A", "B", "C"], qtbot)
    ctl.apply(["A", "C"], ["C"])
    qtbot.wait(10)
    assert ctl.dialog_visible_columns(["A", "B", "C"]) == ["A", "C"]
    assert ctl.dialog_autofit_columns(["A", "B", "C"], ["A", "C"]) == ["C"]


def test_auto_column_width_heuristic_limits() -> None:
    assert auto_column_width_heuristic_ok(1, 100)
    assert not auto_column_width_heuristic_ok(0, 10)
    assert not auto_column_width_heuristic_ok(65, 1)
    assert not auto_column_width_heuristic_ok(8, 600)


def test_queued_header_callbacks_stop_after_the_table_is_deleted(
    vfs,
    node_csv,
    qtbot,
) -> None:
    """Tab 原位替换会删掉旧表格；排队的列宽回调要自己短路，而不是在事件循环里抛 RuntimeError。"""
    model = DataFrameTableModel(read_only=True)
    model.set_dataframe(pd.DataFrame({"A": [1], "B": [1]}))
    table = QTableView()
    proxy = QSortFilterProxyModel(table)
    proxy.setSourceModel(model)
    table.setModel(proxy)
    host = _FakeSheet(vfs, node_csv.id, ".csv", "")
    ctl = SpreadsheetColumnConfigController(host, table, model, proxy)
    ctl.apply(["A", "B"], ["A", "B"])
    ctl.schedule_table_view_refresh()

    table.deleteLater()
    loop = QEventLoop()
    QTimer.singleShot(50, loop.quit)
    loop.exec()
    assert not is_alive(table)

    before = host.chrome_refreshes
    ctl.refresh_table_view_after_load()
    ctl.schedule_header_interactive_switch()
    qtbot.wait(20)
    assert host.chrome_refreshes == before
