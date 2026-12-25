"""模板标记校验：Excel 模板的占位符提取与列比对（与 Word 共用同一套校验逻辑）。"""

from __future__ import annotations

from io import BytesIO
from pathlib import Path

import openpyxl
import pandas as pd

from fx.features.batch_generation.infrastructure.template_marker_validation import TemplateMarkerValidationService
from fx.core.vfs.service import ROOT_NODE_ID, VirtualFsService


def _xlsx(expressions: dict[str, str]) -> bytes:
    workbook = openpyxl.Workbook()
    sheet = workbook.active
    for coordinate, text in expressions.items():
        sheet[coordinate] = text
    buffer = BytesIO()
    workbook.save(buffer)
    return buffer.getvalue()


def _validate(
    vfs: VirtualFsService,
    workspace_root: Path,
    *,
    template_bytes: bytes,
    columns: list[str],
    template_name: str = "模板.xlsx",
) -> object:
    project = vfs.create_folder(ROOT_NODE_ID, "proj_validate")
    vfs.create_file(project.id, template_name, template_bytes)
    data = vfs.create_file(project.id, "数据.csv", b"x")
    row = {column: "v" for column in columns}
    row["模板文件"] = template_name
    df = pd.DataFrame([row])
    return TemplateMarkerValidationService(workspace_root).run(
        vfs,
        data_node_id=data.id,
        df=df,
        row_indices=[0],
        template_column="模板文件",
        data_source_name="数据.csv",
    )


def test_excel_template_variables_matching_columns_passes(
    vfs: VirtualFsService,
    workspace_root: Path,
) -> None:
    """模板引用的列都在表头里时，校验通过。"""
    template = _xlsx({"A1": "{{ 姓名 }}", "A2": "{% for it in 明细 %}", "B2": "{{ it.项目 }}"})
    result = _validate(
        vfs,
        workspace_root,
        template_bytes=template,
        columns=["姓名", "明细", "模板文件"],
    )

    assert result.ok_count == 1
    assert result.bad_count == 0
    assert "均能对上表头" in result.row_details[0][2]


def test_excel_template_missing_column_is_reported(
    vfs: VirtualFsService,
    workspace_root: Path,
) -> None:
    """模板引用了表头没有的列时，点名标出缺失项。"""
    template = _xlsx({"A1": "{{ 姓名 }}", "A2": "{{ 职务 }}"})
    result = _validate(
        vfs,
        workspace_root,
        template_bytes=template,
        columns=["姓名", "模板文件"],
    )

    assert result.bad_count == 1
    assert result.row_details[0][1] == "标签不匹配"
    assert "职务" in result.row_details[0][2]


def test_unsupported_template_suffix_is_reported(
    vfs: VirtualFsService,
    workspace_root: Path,
) -> None:
    """不受支持的后缀走「模板无法解析」，而不是静默通过。"""
    result = _validate(
        vfs,
        workspace_root,
        template_bytes=b"not-a-template",
        columns=["模板文件"],
        template_name="模板.pptx",
    )

    assert result.bad_count == 1
    assert "无法读取主模板" in result.row_details[0][2] or "无法解析" in result.row_details[0][2]
