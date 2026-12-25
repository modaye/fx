"""模板 Jinja 标记与数据列对齐校验。"""

from __future__ import annotations

from fx.features.batch_generation.application.api import TemplateMarkerValidationResult
from fx.ui.generation_task_center import GenerationTaskCenter


def test_columns_cover_template_variables() -> None:
    columns = {"姓名", "单位", "模版文件", "保存文件名"}
    variables = {"姓名", "单位"}
    missing = sorted(v for v in variables if v not in columns and v.strip() not in columns)
    assert missing == []


def test_missing_template_variables_detected() -> None:
    columns = {"姓名", "模版文件", "保存文件名"}
    variables = {"姓名", "职务", " 单位 "}
    missing = sorted(v for v in variables if v not in columns and v.strip() not in columns)
    assert missing == [" 单位 ", "职务"]


def test_validation_result_format_report_is_multiline_and_copyable() -> None:
    result = TemplateMarkerValidationResult(
        data_source_name="data.xlsx · Sheet1",
        total=2,
        processed=2,
        ok_count=1,
        bad_count=1,
        row_details=[
            (0, "通过", "模板「a.docx」· 2 个占位符均能对上表头"),
            (
                1,
                "标签不匹配",
                "模板「b.docx」占位符无法对上数据列：\n  · 职务\n  · 单位",
            ),
        ],
        errors=[
            (1, "模板「b.docx」占位符无法对上数据列：\n  · 职务\n  · 单位"),
        ],
    )
    assert result.summary_text() == "通过 1，不匹配或失败 1"
    report = result.format_report()
    assert "【数据行 2】" in report
    assert "· 职务" in report
    assert "· 单位" in report
    assert "—— 问题明细 ——" in report
    assert "—— 全部逐行结果 ——" in report


def test_generation_task_center_finishes_marker_validation(qapp) -> None:
    center = GenerationTaskCenter(qapp)
    task_id = "tpl-validate-test"
    center.on_task_started(task_id, "校验模板标记", "data.xlsx · Sheet1", 2)
    result = TemplateMarkerValidationResult(
        data_source_name="data.xlsx · Sheet1",
        total=2,
        processed=2,
        ok_count=1,
        bad_count=1,
        row_details=[
            (0, "通过", "模板「a.docx」· 2 个占位符均能对上表头"),
            (
                1,
                "标签不匹配",
                "模板「b.docx」占位符无法对上数据列：\n  · 职务",
            ),
        ],
        errors=[(1, "模板「b.docx」占位符无法对上数据列：\n  · 职务")],
    )
    center.on_task_finished(task_id, result)
    rec = center.get_record(task_id)
    assert rec is not None
    assert rec.task_kind == "template_marker_validate"
    assert rec.state == "completed"
    assert "通过 1" in rec.summary
    assert rec.row_details is not None
    assert len(rec.row_details) == 2
    assert rec.error_detail is not None
    assert "【数据行 2】" in rec.error_detail
    assert "职务" in rec.error_detail
