"""Excel 单变量求解：表头正则匹配与预设序列化。"""

from __future__ import annotations

import pytest
from openpyxl import Workbook
from PySide6.QtCore import QSettings

from fx.domain.goal_seek import (
    GoalSeekPreset,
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
def isolated_qsettings(tmp_path, qapp):  # noqa: ARG001
    QSettings.setDefaultFormat(QSettings.Format.IniFormat)
    QSettings.setPath(QSettings.Format.IniFormat, QSettings.Scope.UserScope, str(tmp_path))
    yield
    s = QSettings()
    s.clear()
    s.sync()


def test_model_row_indices_to_excel_rows() -> None:
    assert model_row_indices_to_excel_rows([0, 2, 0]) == [2, 4]
    assert model_row_indices_to_excel_rows([]) == []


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


def test_write_read_goal_seek_presets_roundtrip(isolated_qsettings) -> None:  # noqa: ARG001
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


def test_preset_from_dict_invalid_regex() -> None:
    assert preset_from_dict(
        {
            "id": "bad",
            "goal_header_pattern": "[",
            "var_header_pattern": "x",
        },
    ) is None
