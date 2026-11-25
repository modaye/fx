"""Excel 单变量求解：表头正则匹配与预设序列化。"""

from __future__ import annotations

import sys

import pytest
from openpyxl import Workbook
from PySide6.QtCore import QSettings
from PySide6.QtWidgets import QHBoxLayout, QWidget

from fx.domain.goal_seek import (
    GoalSeekPreset,
    match_preset_to_headers,
    match_presets_to_headers,
    preset_from_dict,
    preset_to_dict,
)
from fx.services.excel_goal_seek_service import (
    list_sheet_header_names_from_bytes,
    match_presets_on_sheet,
    model_row_indices_to_excel_rows,
)
from fx.ui.user_preferences import read_goal_seek_presets, write_goal_seek_presets


@pytest.fixture
def isolated_qsettings(tmp_path, qapp):
    QSettings.setDefaultFormat(QSettings.Format.IniFormat)
    QSettings.setPath(QSettings.Format.IniFormat, QSettings.Scope.UserScope, str(tmp_path))
    yield
    s = QSettings()
    s.clear()
    s.sync()


def test_model_row_indices_to_excel_rows() -> None:
    assert model_row_indices_to_excel_rows([0, 2, 0]) == [2, 4]
    assert model_row_indices_to_excel_rows([]) == []


def test_resolve_goal_seek_range_uses_flat_header_names(tmp_path) -> None:
    """多行合并表头时按 flat_column_names 下标定位列，而不是末行原始文本。"""
    from io import BytesIO
    from pathlib import Path

    from openpyxl.utils import get_column_letter

    from fx.services.excel.header import clear_excel_header_layout_cache
    from fx.services.excel_goal_seek_service import resolve_goal_seek_range

    wb = Workbook()
    ws = wb.active
    ws.title = "Sheet1"
    ws["A1"] = "封网后"
    ws["A2"] = "状态方程"
    ws["B1"] = "封网后"
    ws["B2"] = "δn"
    # 自第 1 行向下的合并才把第 2 行算进表头；横向标题不再单独下推。
    ws.merge_cells("C1:C2")
    ws["C1"] = "占位"
    ws["A3"] = 1.0
    ws["B3"] = 0.5
    bio = BytesIO()
    wb.save(bio)
    path = Path(tmp_path) / "seek.xlsx"
    path.write_bytes(bio.getvalue())
    clear_excel_header_layout_cache()

    layout_headers = list_sheet_header_names_from_bytes(path.read_bytes(), "Sheet1")
    assert len(layout_headers) >= 2
    goal_h, var_h = layout_headers[0], layout_headers[1]
    goal_col, var_col, start_row, end_row = resolve_goal_seek_range(
        path,
        "Sheet1",
        goal_h,
        var_h,
    )
    assert goal_col == "A"
    assert var_col == "B"
    assert start_row == 3
    assert end_row >= 3
    assert get_column_letter(1) == "A"


def test_match_presets_unique_columns() -> None:
    headers = ["名称", "封网后-状态方程", "封网后δn", "备注"]
    presets = [
        GoalSeekPreset(
            id="a",
            label="封网后",
            goal_header_pattern=r"封网后-状态方程",
            var_header_pattern=r"封网后δn",
        ),
    ]
    matched = match_presets_to_headers(headers, presets)
    assert len(matched) == 1
    assert matched[0].goal_header == "封网后-状态方程"
    assert matched[0].var_header == "封网后δn"


def test_match_presets_skip_ambiguous() -> None:
    headers = ["状态方程A", "状态方程B", "δn1", "δn2"]
    presets = [
        GoalSeekPreset(
            id="b",
            label="",
            goal_header_pattern=r"状态方程",
            var_header_pattern=r"δn",
        ),
    ]
    assert match_presets_to_headers(headers, presets) == []


def test_match_presets_from_workbook_bytes() -> None:
    wb = Workbook()
    ws = wb.active
    ws.title = "Sheet1"
    ws.append(["落线-状态方程", "落线δn", "其他"])
    ws.append([1, 2, 3])
    from io import BytesIO

    bio = BytesIO()
    wb.save(bio)
    data = bio.getvalue()
    presets = [
        GoalSeekPreset(
            id="c",
            label="落线",
            goal_header_pattern=r"落线-状态方程",
            var_header_pattern=r"落线δn",
        ),
    ]
    matched = match_presets_on_sheet(data, "Sheet1", presets)
    assert len(matched) == 1
    assert matched[0].preset.label == "落线"
    headers = list_sheet_header_names_from_bytes(data, "Sheet1")
    assert headers == ["落线-状态方程", "落线δn", "其他"]


def test_preset_roundtrip_dict() -> None:
    p = GoalSeekPreset(
        id="x",
        label="测试",
        goal_header_pattern=r".*方程",
        var_header_pattern=r"δn",
        goal_value=0.5,
    )
    raw = preset_to_dict(p)
    back = preset_from_dict(raw)
    assert back == p


def test_write_read_goal_seek_presets_roundtrip(isolated_qsettings) -> None:
    custom = [
        GoalSeekPreset(
            id="custom-1",
            label="自定义",
            goal_header_pattern=r"公式",
            var_header_pattern=r"变量",
            goal_value=1.0,
        ),
    ]
    write_goal_seek_presets(custom)
    loaded = read_goal_seek_presets()
    assert len(loaded) == 1
    assert loaded[0].label == "自定义"
    assert loaded[0].goal_value == 1.0


def test_match_preset_unique_headers() -> None:
    """公式列和变量列都只命中一列时可以求解。"""
    fit = match_preset_to_headers(
        ["导则落线后-方程A", "导则落线后H2-变量A", "备注"],
        GoalSeekPreset(
            id="luoxian",
            label="落线",
            goal_header_pattern=r".*方程A",
            var_header_pattern=r".*变量A",
        ),
    )
    assert fit.matched is not None
    assert fit.matched.goal_header == "导则落线后-方程A"
    assert fit.matched.var_header == "导则落线后H2-变量A"


def test_match_preset_explains_when_headers_are_ambiguous() -> None:
    """命中多列时不求解，并说明是哪些表头撞在一起。"""
    fit = match_preset_to_headers(
        ["方程A1", "方程A2", "变量A"],
        GoalSeekPreset(
            id="wide",
            label="落线",
            goal_header_pattern="方程A",
            var_header_pattern="变量A",
        ),
    )
    assert fit.matched is None
    assert "公式列：匹配到多列" in fit.explanation
    assert "变量列：变量A" in fit.explanation


class _HeaderSheet:
    """只提供求解按钮刷新需要的表头和文件类型。"""

    def __init__(self, headers: list[str]) -> None:
        self._headers = headers
        self.file_format = ".xlsx"
        self.raw_bytes = b"workbook"

    def preview_headers(self) -> list[str]:
        return list(self._headers)

    def anchor(self) -> QWidget:
        return QWidget()


def test_rule_button_hidden_when_headers_do_not_match(
    isolated_qsettings,
    qapp,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """表头对不上时不显示求解按钮。"""
    from fx.ui.tabs.spreadsheet_goal_seek import SpreadsheetGoalSeekController

    monkeypatch.setattr(sys, "platform", "win32")
    write_goal_seek_presets(
        [
            GoalSeekPreset(
                id="luoxian",
                label="落线",
                goal_header_pattern=r".*方程A",
                var_header_pattern=r".*变量A",
            ),
        ]
    )
    actions = QWidget()
    layout = QHBoxLayout(actions)
    controller = SpreadsheetGoalSeekController(_HeaderSheet(["姓名", "数量"]), actions, layout)
    controller.refresh("sj")

    assert not actions.isVisible()
    assert layout.count() == 0


def test_rule_button_visible_when_headers_match_once(
    isolated_qsettings,
    qapp,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """公式列和变量列都只命中一列时，右上角出现对应按钮。"""
    from fx.ui.tabs.spreadsheet_goal_seek import SpreadsheetGoalSeekController

    monkeypatch.setattr(sys, "platform", "win32")
    write_goal_seek_presets(
        [
            GoalSeekPreset(
                id="luoxian",
                label="落线",
                goal_header_pattern=r".*方程A",
                var_header_pattern=r".*变量A",
            ),
        ]
    )
    actions = QWidget()
    layout = QHBoxLayout(actions)
    controller = SpreadsheetGoalSeekController(
        _HeaderSheet(["导则落线后-方程A", "导则落线后H2-变量A"]),
        actions,
        layout,
    )
    controller.refresh("落线后")

    assert actions.isVisible()
    assert layout.count() == 1
    button = layout.itemAt(0).widget()
    assert button is not None
    assert button.text() == "落线(变量)求解"


def test_preset_from_dict_invalid_regex() -> None:
    assert preset_from_dict(
        {
            "id": "bad",
            "goal_header_pattern": "[",
            "var_header_pattern": "x",
        },
    ) is None
