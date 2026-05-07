"""batch_docx_generation 内部命名与上下文工具（不拉起 docxtpl）。"""

from __future__ import annotations

from pathlib import Path

import pandas as pd
import pytest

from fx.domain.template_generation import DEFAULT_OUTPUT_NAME_RULE, OUTPUT_FILENAME_COLUMN
from fx.services.batch_docx_generation import (
    _build_output_name,
    _row_context,
    planned_batch_docx_output_collides_existing_file,
)
from fx.services.virtual_fs import ROOT_NODE_ID


def test_row_context_nan_to_empty_string() -> None:
    s = pd.Series({"a": 1.0, "b": float("nan"), "c": "ok"})
    ctx = _row_context(s)
    assert ctx["a"] == 1.0
    assert ctx["b"] == ""
    assert ctx["c"] == "ok"


def test_build_output_name_rule() -> None:
    row = {"n": "测试"}
    name = _build_output_name(
        "{{行号}}_{{模板名}}_{{n}}",
        row,
        2,
        "tpl",
    )
    assert name.startswith("003_")
    assert "tpl" in name
    assert "测试" in name
    assert name.endswith(".docx")


def test_coerce_loaded_dataframe_to_strings() -> None:
    from fx.services.spreadsheet_service import coerce_loaded_dataframe_to_strings

    df = pd.DataFrame({"a": [1, 2], "b": ["542201197605246001", "x"]})
    out = coerce_loaded_dataframe_to_strings(df)
    assert str(out["a"].dtype) == "object"
    assert out.iat[0, 0] == "1"
    assert out.iat[0, 1] == "542201197605246001"


@pytest.mark.parametrize(
    ("rel_save", "create_subfolder"),
    [
        ("", False),
        ("out/x.docx", True),
    ],
)
def test_planned_batch_collision_when_target_docx_exists(
    vfs,
    workspace_root: Path,
    rel_save: str,
    create_subfolder: bool,
) -> None:
    """目标解析路径上已存在同名 .docx 时预检为 True。"""
    tpl = workspace_root / "mytpl.docx"
    tpl.write_bytes(b"x")
    parent = vfs.create_folder(ROOT_NODE_ID, "proj")
    data = vfs.create_file(parent.id, "data.csv", b"a")
    row = {"模板文件": str(tpl.resolve()), OUTPUT_FILENAME_COLUMN: rel_save}
    df = pd.DataFrame([row])
    out_parent = parent.id

    if create_subfolder:
        sub = vfs.create_folder(ROOT_NODE_ID, "out")
        conflict_name = "x.docx"
        vfs.create_file(sub.id, conflict_name, b"old")
    else:
        ctx0 = _row_context(df.iloc[0])
        conflict_name = _build_output_name(
            DEFAULT_OUTPUT_NAME_RULE,
            ctx0,
            0,
            "mytpl",
        )
        vfs.create_file(parent.id, conflict_name, b"old")

    assert planned_batch_docx_output_collides_existing_file(
        vfs,
        workspace_root,
        data_node_id=data.id,
        df=df,
        row_indices=[0],
        template_column="模板文件",
        output_filename_column=OUTPUT_FILENAME_COLUMN,
        output_parent_id=out_parent,
    )


def test_planned_batch_no_collision_when_target_missing(vfs, workspace_root: Path) -> None:
    tpl = workspace_root / "mytpl.docx"
    tpl.write_bytes(b"x")
    parent = vfs.create_folder(ROOT_NODE_ID, "proj2")
    data = vfs.create_file(parent.id, "data.csv", b"a")
    df = pd.DataFrame(
        [{"模板文件": str(tpl.resolve()), OUTPUT_FILENAME_COLUMN: "nested/y.docx"}]
    )
    assert not planned_batch_docx_output_collides_existing_file(
        vfs,
        workspace_root,
        data_node_id=data.id,
        df=df,
        row_indices=[0],
        template_column="模板文件",
        output_filename_column=OUTPUT_FILENAME_COLUMN,
        output_parent_id=parent.id,
    )
