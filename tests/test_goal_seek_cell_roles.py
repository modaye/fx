"""求解前角色体检：公式列必须是公式、变量列必须是常量，填反要能识别出来。

历史缺陷：用户在「Excel 变量求解规则」里把两段正则填反后，Excel 每行都抛
「引用无效」，代码统一计为失败，界面只剩「成功 0 行，未收敛或失败 N 行」，
既看不出原因，也看不出该改哪里。
"""

from __future__ import annotations

from io import BytesIO
from pathlib import Path

import pytest
from openpyxl import Workbook

from fx.domain.goal_seek import GoalSeekCellRole, GoalSeekPreset, MatchedGoalSeek
from fx.services.excel_goal_seek_service import (
    inspect_goal_seek_cell_roles,
    run_matched_goal_seek,
)

_GOAL_HEADER = "设计手册落线后状态-方程B"
_VAR_HEADER = "设计手册落线后δn-变量B"


def _write_workbook(path: Path, *, goal_formula: bool, var_formula: bool) -> Path:
    """构造一张只有一行数据的工作表，按需要把两列写成公式或常量。"""
    wb = Workbook()
    ws = wb.active
    ws.title = "落线后"
    ws.append([_VAR_HEADER, _GOAL_HEADER])
    if var_formula:
        ws.append(["=1+1", "=B2^3-B2"])
    elif goal_formula:
        ws.append([500, "=A2^3-4.156*A2^2-553474.432"])
    else:
        ws.append([500, 123407525.568])
    path.parent.mkdir(parents=True, exist_ok=True)
    wb.save(path)
    return path


def test_role_detects_correct_configuration(tmp_path: Path) -> None:
    path = _write_workbook(tmp_path / "ok.xlsx", goal_formula=True, var_formula=False)

    role = inspect_goal_seek_cell_roles(
        path, "落线后", goal_col="B", var_col="A", sample_row=2
    )

    assert role.goal_is_formula is True
    assert role.var_is_formula is False
    assert role.is_usable is True
    assert role.looks_swapped is False
    assert role.problem_text() is None


def test_role_detects_swapped_configuration(tmp_path: Path) -> None:
    """公式列指向常量、变量列指向公式——截图里用户正是这样填反的。"""
    path = _write_workbook(tmp_path / "swapped.xlsx", goal_formula=True, var_formula=False)

    # 把两列对调：goal 看到 A 列（常量 500），var 看到 B 列（公式）
    role = inspect_goal_seek_cell_roles(
        path, "落线后", goal_col="A", var_col="B", sample_row=2
    )

    assert role.looks_swapped is True
    assert role.is_usable is False
    problem = role.problem_text()
    assert problem is not None
    assert "填反" in problem
    assert "互换" in problem


def test_role_reports_when_both_columns_are_constants(tmp_path: Path) -> None:
    path = _write_workbook(tmp_path / "flat.xlsx", goal_formula=False, var_formula=False)

    role = inspect_goal_seek_cell_roles(
        path, "落线后", goal_col="B", var_col="A", sample_row=2
    )

    assert role.is_usable is False
    assert "都不是公式" in (role.problem_text() or "")


def test_role_reports_when_variable_column_is_a_formula(tmp_path: Path) -> None:
    path = _write_workbook(tmp_path / "varformula.xlsx", goal_formula=True, var_formula=True)

    role = inspect_goal_seek_cell_roles(
        path, "落线后", goal_col="B", var_col="A", sample_row=2
    )

    assert role.is_usable is False
    assert "只能改写常量单元格" in (role.problem_text() or "")


def test_role_is_permissive_when_sheet_is_missing(tmp_path: Path) -> None:
    """工作表读不到时不阻断求解，交给后续步骤报错。"""
    path = _write_workbook(tmp_path / "ok.xlsx", goal_formula=True, var_formula=False)

    role = inspect_goal_seek_cell_roles(
        path, "不存在的表", goal_col="B", var_col="A", sample_row=2
    )

    assert role.is_usable is True


def test_run_matched_goal_seek_rejects_swapped_rule_before_touching_excel(
    tmp_path: Path,
) -> None:
    """填反的规则必须立刻给出改配置的指引，而不是逐行失败后报「未收敛」。"""
    path = _write_workbook(tmp_path / "swapped.xlsx", goal_formula=True, var_formula=False)
    matched = MatchedGoalSeek(
        preset=GoalSeekPreset(
            id="swapped",
            label="手册落线后",
            goal_header_pattern=_VAR_HEADER,
            var_header_pattern=_GOAL_HEADER,
        ),
        goal_header=_VAR_HEADER,
        var_header=_GOAL_HEADER,
    )

    with pytest.raises(ValueError) as excinfo:
        run_matched_goal_seek(path, "落线后", matched, excel_rows=[2])

    message = str(excinfo.value)
    assert "填反" in message
    assert "Excel 变量求解规则" in message


@pytest.mark.parametrize(
    ("goal_is_formula", "var_is_formula", "expected"),
    [
        (True, False, "usable"),
        (False, True, "swapped"),
        (False, False, "neither"),
        (True, True, "var_is_formula"),
    ],
)
def test_role_problem_classification(
    goal_is_formula: bool,
    var_is_formula: bool,
    expected: str,
) -> None:
    role = GoalSeekCellRole(
        goal_is_formula=goal_is_formula,
        var_is_formula=var_is_formula,
        goal_sample="B2 示例",
        var_sample="A2 示例",
    )

    if expected == "usable":
        assert role.is_usable is True
        assert role.problem_text() is None
        return
    assert role.is_usable is False
    problem = role.problem_text() or ""
    assert problem
    if expected == "swapped":
        assert role.looks_swapped is True
        assert "填反" in problem
    elif expected == "neither":
        assert "都不是公式" in problem
    else:
        assert "只能改写常量单元格" in problem
