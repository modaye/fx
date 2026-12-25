"""Excel 模板引擎：类型还原、单元格表达式、区域扩展与对象保真。"""

from __future__ import annotations

import re
from datetime import datetime
from io import BytesIO
from pathlib import Path

import openpyxl
import pandas as pd
import pytest
from openpyxl.chart import BarChart, Reference
from openpyxl.comments import Comment
from openpyxl.formatting.rule import CellIsRule
from openpyxl.styles import Border, Font, PatternFill, Side

from fx.features.batch_generation.infrastructure.batch_docx.service import BatchDocxGenerationService
from fx.services.template_engine.excel.cells import (
    build_variable_source,
    extract_jinja_variables,
)
from fx.services.template_engine.excel.regions import (
    adjust_formula_rows,
    find_loop_regions,
)
from fx.services.template_engine.excel.service import ExcelTemplateEngine
from fx.services.template_engine.excel.values import (
    CellTypeHint,
    CellValueCoercer,
    parse_cell_reference,
)
from fx.core.vfs.service import ROOT_NODE_ID, VirtualFsService

THIN = Side(style="thin")
BOX = Border(left=THIN, right=THIN, top=THIN, bottom=THIN)


def _save(workbook: openpyxl.Workbook) -> bytes:
    buffer = BytesIO()
    workbook.save(buffer)
    return buffer.getvalue()


def _load(data: bytes) -> openpyxl.Workbook:
    return openpyxl.load_workbook(BytesIO(data))


def _range_end_row(formula: str) -> int:
    """取出 ``=SUM(X2:X100)`` 这类区域引用中的结束行号。"""
    match = re.search(r":\$?[A-Z]+\$?(\d+)", formula)
    assert match is not None, formula
    return int(match.group(1))


# ------------------------------------------------------------------ 类型还原


@pytest.mark.parametrize(
    ("raw", "hint", "expected"),
    [
        ("1234.5", CellTypeHint(data_type="s", number_format="#,##0.00"), 1234.5),
        ("1234.5", CellTypeHint(data_type="s", number_format="General"), "1234.5"),
        ("42", CellTypeHint(data_type="s", number_format="0"), 42),
        ("1,234.5", CellTypeHint(data_type="s", number_format="#,##0.00"), 1234.5),
        ("2026-01-02", CellTypeHint(data_type="s", number_format="yyyy-mm-dd"), datetime(2026, 1, 2)),
        ("007", CellTypeHint(data_type="s", number_format="@"), "007"),
        ("50%", CellTypeHint(data_type="s", number_format="0.00%"), 0.5),
        ("0.5", CellTypeHint(data_type="s", number_format="0.00%"), 0.5),
        ("", CellTypeHint(data_type="s", number_format="#,##0"), None),
        ("暂无", CellTypeHint(data_type="s", number_format="#,##0"), "暂无"),
    ],
)
def test_coerce_restores_type_by_cell_hint(
    raw: str,
    hint: CellTypeHint,
    expected: object,
) -> None:
    """金额/日期按目标格式还原，文本格式与原样文本保守保留。"""
    assert CellValueCoercer().coerce(raw, hint) == expected


def test_coerce_keeps_non_string_values_untouched() -> None:
    coercer = CellValueCoercer()
    assert coercer.coerce(12.5, CellTypeHint()) == 12.5
    assert coercer.coerce(None, CellTypeHint()) is None


def test_parse_cell_reference() -> None:
    assert parse_cell_reference("A1") == (1, 1)
    assert parse_cell_reference("$D$12") == (12, 4)
    assert parse_cell_reference("表1!A1") is None
    assert parse_cell_reference("A1:B2") is None
    assert parse_cell_reference("A") is None


# ------------------------------------------------------------------ 变量提取


def test_extract_variables_from_loop_and_plain_expressions() -> None:
    source = build_variable_source(
        [
            ("A1", "{% for it in 明细 %}"),
            ("B1", "{{ it.项目 }}"),
            ("A2", "{% endfor %}"),
            ("C1", "项目：{{ 标题 }}"),
        ]
    )
    assert extract_jinja_variables(source) == {"明细", "标题"}


def test_extract_variables_survives_broken_expression() -> None:
    """单条坏表达式不应让整个校验失败。"""
    assert extract_jinja_variables("{{ 甲 }}{% if %}") == set()


# ------------------------------------------------------------- 公式行号调整


def test_adjust_formula_rows_on_deletion() -> None:
    # 删除第 3 行后，指向第 4 行及之后的引用上移一行；第 2 行引用不变。
    assert adjust_formula_rows("=SUM(E2:E2)", start_row=3, removed_rows=1) == "=SUM(E2:E2)"
    assert adjust_formula_rows("=SUM(E4:E4)", start_row=3, removed_rows=1) == "=SUM(E3:E3)"


def test_adjust_formula_rows_on_insertion() -> None:
    assert (
        adjust_formula_rows("=SUM(E4:E4)", start_row=3, inserted_rows=2, inserted_at=3)
        == "=SUM(E6:E6)"
    )


# ------------------------------------------------------------------ 渲染主流程


def test_render_replaces_values_and_keeps_type() -> None:
    workbook = openpyxl.Workbook()
    sheet = workbook.active
    sheet.title = "封面"
    sheet["A1"] = "{{ 公司 }}"
    sheet["B1"] = "{{ 金额 }}"
    sheet["B1"].number_format = "#,##0.00"
    sheet["C1"] = "{{ 日期 }}"
    sheet["C1"].number_format = "yyyy-mm-dd"
    sheet["D1"] = "合计：{{ 金额 }}"
    data = _save(workbook)

    out = ExcelTemplateEngine().render_bytes(
        data,
        {"公司": "某公司", "金额": "1234.5", "日期": "2026-01-02"},
    )
    result = _load(out)["封面"]

    assert result["A1"].value == "某公司"
    assert result["B1"].value == 1234.5
    assert result["B1"].data_type == "n"
    assert result["C1"].value == datetime(2026, 1, 2)
    # 混排文本只能是字符串
    assert result["D1"].value == "合计：1234.5"


def test_render_reports_missing_column_with_cell_address() -> None:
    workbook = openpyxl.Workbook()
    workbook.active["A1"] = "{{ 缺失列 }}"
    with pytest.raises(ValueError, match="A1"):
        ExcelTemplateEngine().render_bytes(_save(workbook), {})


def test_render_expands_loop_and_keeps_styles_and_formulas() -> None:
    workbook = openpyxl.Workbook()
    sheet = workbook.active
    sheet.title = "明细"
    sheet["A2"] = "{% for it in 明细 %}"
    sheet["B2"] = "{{ it.项目 }}"
    sheet["C2"] = "{{ it.数量 }}"
    sheet["D2"] = "=C2*2"
    for column in range(1, 5):
        cell = sheet.cell(row=2, column=column)
        cell.border = BOX
        cell.font = Font(name="宋体", bold=True)
        cell.fill = PatternFill("solid", fgColor="FFF0F0")
    sheet.row_dimensions[2].height = 24
    sheet["A3"] = "{% endfor %}"
    sheet["A6"] = "合计"
    # 模板作者留足余量，扩展后的明细行自然落在范围内——本引擎不推断范围。
    sheet["D6"] = "=SUM(D2:D100)"
    data = _save(workbook)

    out = ExcelTemplateEngine().render_bytes(
        data,
        {"明细": [{"项目": "甲", "数量": 2}, {"项目": "乙", "数量": 3}, {"项目": "丙", "数量": 4}]},
    )
    result = _load(out)["明细"]

    assert [result.cell(row=row, column=2).value for row in (2, 3, 4)] == ["甲", "乙", "丙"]
    assert [result.cell(row=row, column=4).value for row in (2, 3, 4)] == ["=C2*2", "=C3*2", "=C4*2"]
    # 合计公式随行号平移（原第 6 行 → 第 7 行）。
    # 范围本身按行增删同步调整：删 endfor 1 行、插 2 行，净 +1，与 Excel 自身行为一致，
    # 因此留足余量的 D2:D100 变为 D2:D101——范围只会变大不会变小，始终覆盖全部明细行。
    # 明细区从 1 行变 3 行（+2），endfor 行被移除（-1），故合计由第 6 行落到第 7 行。
    assert result["D7"].value == "=SUM(D2:D101)"
    assert result["A7"].value == "合计"
    # 样式与行高必须逐行继承。
    for row in (3, 4):
        cell = result.cell(row=row, column=2)
        assert cell.border.left.style == "thin"
        assert cell.font.name == "宋体"
        assert cell.font.bold is True
        assert result.row_dimensions[row].height == 24
    # 样式与行高必须逐行继承。
    for row in (3, 4):
        cell = result.cell(row=row, column=2)
        assert cell.border.left.style == "thin"
        assert cell.font.name == "宋体"
        assert cell.font.bold is True
        assert result.row_dimensions[row].height == 24


def test_render_keeps_sum_range_covering_shrunk_region() -> None:
    """
    明细行减少时，留足余量的汇总范围仍须覆盖数据。

    行级操作会按 Excel 自身的语义调整范围（删 1 行则 ``C2:C100`` → ``C2:C99``），
    与在 Excel 里手工删除行的结果一致；关键是**余量足够时始终覆盖数据区**。
    """
    workbook = openpyxl.Workbook()
    sheet = workbook.active
    sheet["A2"] = "{% for it in 明细 %}"
    sheet["B2"] = "{{ it.项目 }}"
    sheet["C2"] = "{{ it.数量 }}"
    sheet["A3"] = "{% endfor %}"
    sheet["A6"] = "合计"
    sheet["C6"] = "=SUM(C2:C100)"
    data = _save(workbook)

    out = ExcelTemplateEngine().render_bytes(data, {"明细": [{"项目": "甲", "数量": 1}]})
    result = _load(out).active

    # 删掉 endfor 一行后，合计行由第 6 行上移到第 5 行，范围随之收一行但仍远大于数据区。
    formula = str(result["C5"].value)
    assert formula.startswith("=SUM(C2:C")
    assert _range_end_row(formula) >= 90, formula


def test_render_keeps_sum_range_covering_expanded_region() -> None:
    """明细行变多时，留足余量的汇总范围必须仍然覆盖全部明细行。"""
    workbook = openpyxl.Workbook()
    sheet = workbook.active
    sheet["A2"] = "{% for it in 明细 %}"
    sheet["B2"] = "{{ it.项目 }}"
    sheet["C2"] = "{{ it.数量 }}"
    sheet["A3"] = "{% endfor %}"
    sheet["A6"] = "合计"
    sheet["C6"] = "=SUM(C2:C100)"
    data = _save(workbook)

    rows = [{"项目": f"项{index}", "数量": index} for index in range(10)]
    out = ExcelTemplateEngine().render_bytes(data, {"明细": rows})
    result = _load(out).active

    # 明细占第 2~11 行；删 1 行插 9 行，净 +8，合计落在第 14 行。
    formula = str(result["C14"].value)
    assert formula.startswith("=SUM(C2:C")
    # 范围下界必须不小于最后一行明细（第 11 行）。
    assert _range_end_row(formula) >= 11, formula


def test_render_keeps_chart_condition_and_comment() -> None:
    """图表、条件格式与批注必须保留——这正是弃用 xltpl 的原因。"""
    workbook = openpyxl.Workbook()
    sheet = workbook.active
    sheet.title = "报表"
    sheet["A1"] = "{% for it in 明细 %}"
    sheet["B1"] = "{{ it.值 }}"
    sheet["A2"] = "{% endfor %}"
    sheet["D1"] = "备注"
    sheet["D1"].comment = Comment("模板批注", "作者")
    sheet.conditional_formatting.add(
        "B1:B9",
        CellIsRule(
            operator="greaterThan",
            formula=["1"],
            fill=PatternFill("solid", fgColor="FFC7CE"),
        ),
    )
    chart = BarChart()
    chart.add_data(Reference(sheet, min_col=2, min_row=1, max_row=2))
    sheet.add_chart(chart, "F1")
    data = _save(workbook)

    out = ExcelTemplateEngine().render_bytes(data, {"明细": [{"值": 5}, {"值": 7}]})
    result = _load(out)["报表"]

    assert len(result._charts) == 1
    assert len(list(result.conditional_formatting)) == 1
    assert result["D1"].comment is not None
    assert result["D1"].comment.text == "模板批注"


def test_render_empty_loop_removes_template_rows() -> None:
    workbook = openpyxl.Workbook()
    sheet = workbook.active
    sheet["A1"] = "{% for it in 明细 %}"
    sheet["B1"] = "{{ it.项目 }}"
    sheet["A2"] = "{% endfor %}"
    sheet["A4"] = "尾部"
    data = _save(workbook)

    out = ExcelTemplateEngine().render_bytes(data, {"明细": []})
    result = _load(out).active

    # for 行与循环体同行（第 1 行）、endfor 在第 2 行，共删 2 行，尾部内容从第 4 行落到第 2 行。
    assert result["A2"].value == "尾部"
    assert result["B2"].value is None


def test_render_covers_multiple_sheets() -> None:
    workbook = openpyxl.Workbook()
    cover = workbook.active
    cover.title = "封面"
    cover["A1"] = "{{ 标题 }}"
    detail = workbook.create_sheet("明细")
    detail["A1"] = "{{ 标题 }}"
    data = _save(workbook)

    out = ExcelTemplateEngine().render_bytes(data, {"标题": "报告"})
    result = _load(out)

    assert result["封面"]["A1"].value == "报告"
    assert result["明细"]["A1"].value == "报告"


def test_extract_variables_reads_file(tmp_path: Path) -> None:
    workbook = openpyxl.Workbook()
    sheet = workbook.active
    sheet["A1"] = "{{ 标题 }}"
    sheet["A2"] = "{% for it in 明细 %}"
    sheet["B2"] = "{{ it.项目 }}"
    sheet["A3"] = "{% endfor %}"
    path = tmp_path / "tpl.xlsx"
    path.write_bytes(_save(workbook))

    assert ExcelTemplateEngine().extract_variables(path) == {"标题", "明细"}


def test_find_loop_regions_accepts_marker_sharing_row_with_data() -> None:
    """``for`` 与首个数据单元格常写在同一行，这种写法必须被识别。"""
    workbook = openpyxl.Workbook()
    sheet = workbook.active
    sheet["A1"] = "{% for it in 明细 %}"
    sheet["B1"] = "{{ it.项目 }}"
    sheet["A2"] = "{% endfor %}"
    regions = find_loop_regions(sheet)

    assert len(regions) == 1
    assert (regions[0].body_start, regions[0].body_end) == (1, 1)


def test_find_loop_regions_ignores_inline_loop() -> None:
    """同格闭合的循环按内联文本处理，不构成纵向区域。"""
    workbook = openpyxl.Workbook()
    sheet = workbook.active
    sheet["A1"] = "{% for x in xs %}{{ x }}{% endfor %}"
    assert find_loop_regions(sheet) == []


# ------------------------------------------------- 与批量生成服务的端到端串联


def test_batch_service_writes_xlsx_to_virtual_tree(
    vfs: VirtualFsService,
    workspace_root: Path,
) -> None:
    """xlsx 模板走完整批量链路：解析模板 → 渲染 → 落盘为 .xlsx。"""
    workbook = openpyxl.Workbook()
    sheet = workbook.active
    sheet.title = "通知"
    sheet["A1"] = "致：{{ 姓名 }}"
    sheet["A2"] = "{{ 金额 }}"
    sheet["A2"].number_format = "#,##0.00"

    project = vfs.create_folder(ROOT_NODE_ID, "proj_xlsx")
    out = vfs.create_folder(ROOT_NODE_ID, "out_xlsx")
    vfs.create_file(project.id, "模板.xlsx", _save(workbook))
    data = vfs.create_file(project.id, "数据.csv", b"x")

    df = pd.DataFrame(
        [
            {"模板文件": "模板.xlsx", "保存文件名": "通知_张三", "姓名": "张三", "金额": "1234.5"},
        ]
    )

    result = BatchDocxGenerationService(workspace_root).run(
        vfs,
        data_node_id=data.id,
        df=df,
        row_indices=[0],
        template_column="模板文件",
        output_filename_column="保存文件名",
        output_parent_id=out.id,
    )

    assert (result.success, result.failed) == (1, 0)
    landed = list(vfs.list_children(out.id))
    assert [child.name for child in landed] == ["通知_张三.xlsx"]

    produced = _load(vfs.read_file_bytes(landed[0].id))["通知"]
    assert produced["A1"].value == "致：张三"
    assert produced["A2"].value == 1234.5
    assert produced["A2"].number_format == "#,##0.00"
