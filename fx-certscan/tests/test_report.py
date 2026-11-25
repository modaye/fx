"""Excel 报告测试：默认路径、内容与状态配色。"""

from __future__ import annotations

from datetime import date, datetime
from pathlib import Path

import pytest
from openpyxl import load_workbook

from fx_certscan.report import (
    REPORT_NAME_TEMPLATE,
    RESULT_FOLDER_NAME,
    default_report_path,
    write_report,
)
from fx_certscan.sheet_style import CONTENT_ROW_HEIGHT
from fx_certscan.types import CertStatus, ImageScanResult, ScanSummary, Verdict


def make_result(name: str, status: CertStatus, **kwargs) -> ImageScanResult:  # noqa: ANN003
    verdict = Verdict(
        status=status,
        expires_on=kwargs.get("expires_on"),
        days_left=kwargs.get("days_left"),
        reason=kwargs.get("reason", "测试原因"),
        rule_name=kwargs.get("rule_name", ""),
    )
    return ImageScanResult(
        path=Path(r"D:\证件") / name,
        filename=name,
        verdict=verdict,
        ocr_text=kwargs.get("ocr_text", "有效期至：2025年12月31日"),
        line_count=2,
    )


def test_default_report_path_is_sibling_with_timestamp(tmp_path: Path) -> None:
    """报告放在扫描目录同级的「证件扫描结果」里，文件名带时间戳。"""
    folder = tmp_path / "证件照片"
    folder.mkdir()

    path = default_report_path(folder, now=datetime(2026, 11, 7, 22, 30, 15))

    assert path.parent == folder.parent / RESULT_FOLDER_NAME
    assert path.name == REPORT_NAME_TEMPLATE.format(folder="证件照片", stamp="20261107_223015")
    assert path.suffix == ".xlsx"


def test_default_report_path_avoids_overwrite(tmp_path: Path) -> None:
    """不同时间生成的报告文件名不同，不会互相覆盖。"""
    folder = tmp_path / "docs"
    folder.mkdir()

    first = default_report_path(folder, now=datetime(2026, 11, 7, 10, 0, 0))
    second = default_report_path(folder, now=datetime(2026, 11, 7, 10, 0, 1))

    assert first != second


def test_write_report_creates_file_with_headers(tmp_path: Path) -> None:
    """报告含表头和数据行，不含底部汇总文字。"""
    summary = ScanSummary(
        results=[
            make_result("过期.png", CertStatus.EXPIRED, expires_on=date(2025, 1, 1), days_left=-30),
            make_result("有效.png", CertStatus.VALID, expires_on=date(2028, 1, 1), days_left=400),
        ]
    )
    out = tmp_path / "report.xlsx"

    written = write_report(summary, out)

    assert written == out
    assert out.is_file()

    workbook = load_workbook(out)
    sheet = workbook["有效期扫描"]
    assert sheet["A1"].value == "序号"
    assert sheet["B1"].value == "工作区内路径"
    assert sheet["C1"].value == "来源"
    assert sheet["D1"].value == "状态"
    assert sheet["L1"].value == "OCR 摘要"
    assert sheet["M1"].value is None
    assert sheet["B2"].value == "D:/证件/过期.png"
    assert sheet["C2"].value == "图片文件"
    assert sheet["D2"].value == "已过期"
    assert sheet["E2"].value == "2025-01-01"
    assert sheet["B3"].value == "D:/证件/有效.png"
    workbook.close()


def test_write_report_colors_by_status(tmp_path: Path) -> None:
    """过期/有效使用不同底色，便于一眼分辨。"""
    summary = ScanSummary(
        results=[
            make_result("bad.png", CertStatus.EXPIRED, days_left=-1),
            make_result("good.png", CertStatus.VALID, days_left=100),
        ]
    )
    out = tmp_path / "colored.xlsx"
    write_report(summary, out)

    workbook = load_workbook(out)
    sheet = workbook["有效期扫描"]
    bad_fill = sheet["C2"].fill.start_color.rgb
    good_fill = sheet["C3"].fill.start_color.rgb

    assert bad_fill != good_fill
    assert "FFE0E0" in str(bad_fill)  # 过期：浅红
    assert "E8F5E9" in str(good_fill)  # 有效：浅绿
    workbook.close()


def test_write_report_has_no_summary_text(tmp_path: Path) -> None:
    """结果表只保留数据行，不在末尾写「扫描合计」之类的总结。"""
    summary = ScanSummary(
        results=[
            make_result("a.png", CertStatus.EXPIRED, days_left=-1),
            make_result("b.png", CertStatus.URGENT, days_left=5),
            make_result("c.png", CertStatus.PERMANENT),
        ],
        cancelled=True,
        duplicate_skipped=2,
    )
    out = tmp_path / "summary.xlsx"
    write_report(summary, out)

    workbook = load_workbook(out)
    sheet = workbook["有效期扫描"]
    joined = " ".join(
        str(cell.value) for row in sheet.iter_rows() for cell in row if cell.value
    )
    workbook.close()

    assert "扫描合计" not in joined
    assert "中止" not in joined
    assert sheet.max_row == 4


def test_write_report_sets_row_height_and_border(tmp_path: Path) -> None:
    """数据行高 20，内容单元格带边框。"""
    summary = ScanSummary(results=[make_result("a.png", CertStatus.VALID)])
    out = tmp_path / "style.xlsx"
    write_report(summary, out)

    workbook = load_workbook(out)
    sheet = workbook["有效期扫描"]
    assert sheet.row_dimensions[2].height == CONTENT_ROW_HEIGHT
    assert sheet["B2"].border.left.style == "thin"
    assert sheet["D2"].border.bottom.style == "thin"
    workbook.close()


def test_write_report_creates_parent_dir(tmp_path: Path) -> None:
    """目标父目录不存在时自动创建。"""
    out = tmp_path / "nested" / "deep" / "r.xlsx"
    write_report(ScanSummary(results=[]), out)

    assert out.is_file()


def test_write_report_raises_on_unwritable_target(tmp_path: Path) -> None:
    """目标不可写时抛出明确异常，便于界面提示。"""
    from fx_certscan.report import ReportWriteError

    out = tmp_path / "locked.xlsx"
    out.mkdir()  # 用目录占位，模拟不可写

    with pytest.raises(ReportWriteError):
        write_report(ScanSummary(results=[make_result("a.png", CertStatus.VALID)]), out)


def test_write_report_truncates_long_ocr_text(tmp_path: Path) -> None:
    """超长 OCR 文本应截断，避免单元格内容爆炸。"""
    long_text = "有效期" * 500
    summary = ScanSummary(
        results=[make_result("long.png", CertStatus.VALID, ocr_text=long_text)]
    )
    out = tmp_path / "long.xlsx"
    write_report(summary, out)

    workbook = load_workbook(out)
    snippet = workbook["有效期扫描"]["L2"].value

    assert len(snippet) <= 301
    assert snippet.endswith("…")
    workbook.close()


def test_report_cells_are_centered(tmp_path: Path) -> None:
    """有效期扫描和按文件汇总的每个单元格都居中。"""
    summary = ScanSummary(
        results=[
            make_result(
                "过期.png",
                CertStatus.EXPIRED,
                expires_on=date(2025, 1, 1),
                days_left=-10,
            )
        ]
    )
    summary.results[0].doc_name = "证件.docx"
    summary.results[0].image_index = 1
    summary.results[0].image_total = 2
    out = tmp_path / "centered.xlsx"
    write_report(summary, out)

    workbook = load_workbook(out)
    for name in ("有效期扫描", "按文件汇总"):
        sheet = workbook[name]
        for row in sheet.iter_rows(min_row=1, max_row=sheet.max_row, max_col=sheet.max_column):
            for cell in row:
                assert cell.alignment.horizontal == "center", name
                assert cell.alignment.vertical == "center", name
    workbook.close()


def test_report_path_column_uses_full_workspace_path(tmp_path: Path) -> None:
    """
    路径列必须写入完整工作区路径，而不是仅文件名。

    报告是给用户定位文件用的，只写文件名时同名文件无法区分。
    """
    summary = ScanSummary(
        results=[
            make_result("过期.png", CertStatus.EXPIRED, expires_on=date(2025, 1, 1), days_left=-10)
        ]
    )
    # 模拟服务层已把展示路径写入 path
    summary.results[0].path = Path("证件测试 / 2024年度 / 过期.png")
    out = tmp_path / "path.xlsx"
    write_report(summary, out)

    workbook = load_workbook(out)
    sheet = workbook["有效期扫描"]

    assert sheet["B1"].value == "工作区内路径"
    assert sheet["B2"].value == "证件测试 / 2024年度 / 过期.png"
    workbook.close()


def test_report_path_normalizes_backslashes(tmp_path: Path) -> None:
    """Windows 风格反斜杠统一成 ``/``，与界面上看到的路径一致。"""
    summary = ScanSummary(
        results=[make_result("a.png", CertStatus.EXPIRED, days_left=-1)]
    )
    summary.results[0].path = Path(r"证件测试\2024年度\a.png")
    out = tmp_path / "sep.xlsx"
    write_report(summary, out)

    workbook = load_workbook(out)
    value = workbook["有效期扫描"]["B2"].value

    assert "\\" not in value
    assert value == "证件测试/2024年度/a.png"
    workbook.close()


# --------------------------------------------------------------------------- #
# Word 内嵌图片：来源列与「按文件汇总」表
# --------------------------------------------------------------------------- #


def make_docx_result(
    doc_name: str,
    status: CertStatus,
    *,
    index: int,
    total: int,
    path: str | None = None,
) -> ImageScanResult:
    return ImageScanResult(
        path=Path(path or r"D:\证件") / doc_name,
        filename=doc_name,
        verdict=Verdict(status=status, reason="测试原因"),
        ocr_text="有效期至：2025年12月31日",
        line_count=2,
        doc_name=doc_name,
        image_index=index,
        image_total=total,
    )


def test_item_label_shows_docx_image_index() -> None:
    """Word 内嵌图片的标识要能定位到具体第几张。"""
    result = make_docx_result("身份证.docx", CertStatus.VALID, index=2, total=3)

    assert result.item_label == "身份证.docx [图片 2/3]"
    assert result.source_label == "Word 内嵌"
    assert result.from_docx is True


def test_plain_image_label_is_filename() -> None:
    """独立图片的标识就是文件名，来源列标为「图片文件」。"""
    result = make_result("a.png", CertStatus.VALID)

    assert result.item_label == "a.png"
    assert result.source_label == "图片文件"
    assert result.from_docx is False


def test_report_has_no_file_sheet_without_docx(tmp_path: Path) -> None:
    """纯图片场景不生成额外的汇总表，避免多一个空表。"""
    summary = ScanSummary(results=[make_result("a.png", CertStatus.VALID)])
    out = tmp_path / "no_docx.xlsx"
    write_report(summary, out)

    workbook = load_workbook(out)
    assert workbook.sheetnames == ["有效期扫描"]
    workbook.close()


def test_report_file_sheet_groups_by_document(tmp_path: Path) -> None:
    """
    「按文件汇总」表：一个文档一行，给出图片数、最差状态与状态分布。

    这样用户既能逐张核对，也能一眼看出「这份材料整体能不能用」。
    """
    summary = ScanSummary(
        results=[
            make_docx_result("张三.docx", CertStatus.VALID, index=1, total=2),
            make_docx_result("张三.docx", CertStatus.EXPIRED, index=2, total=2),
            make_result("李四.png", CertStatus.VALID),
        ]
    )
    out = tmp_path / "by_file.xlsx"
    write_report(summary, out)

    workbook = load_workbook(out)
    sheet = workbook["按文件汇总"]

    assert sheet["A1"].value == "序号"
    assert sheet["B1"].value == "文件名"
    assert sheet["D1"].value == "图片数"
    assert sheet["E1"].value == "最差状态"

    # 张三.docx：2 张，最差状态为已过期
    assert sheet["B2"].value == "张三.docx"
    assert sheet["C2"].value == "Word 文档"
    assert sheet["D2"].value == 2
    assert sheet["E2"].value == "已过期"
    assert "有效 1" in sheet["F2"].value and "已过期 1" in sheet["F2"].value

    # 李四.png：独立图片
    assert sheet["B3"].value == "李四.png"
    assert sheet["C3"].value == "图片文件"
    assert sheet["D3"].value == 1
    workbook.close()


def test_file_sheet_worst_status_prioritizes_actionable(tmp_path: Path) -> None:
    """不合格应压过「有效」，让汇总行直接显示需要处理的那一项。"""
    summary = ScanSummary(
        results=[
            make_docx_result("参保.docx", CertStatus.VALID, index=1, total=2),
            make_docx_result("参保.docx", CertStatus.NOT_QUALIFIED, index=2, total=2),
        ]
    )
    out = tmp_path / "worst.xlsx"
    write_report(summary, out)

    workbook = load_workbook(out)
    assert workbook["按文件汇总"]["E2"].value == "不合格"
    workbook.close()


def test_detail_sheet_does_not_repeat_scope_summary(tmp_path: Path) -> None:
    """Word 数量和重复跳过只留在任务提示里，不写进明细表末尾。"""
    summary = ScanSummary(
        results=[make_docx_result("a.docx", CertStatus.VALID, index=1, total=1)],
        duplicate_skipped=3,
    )
    out = tmp_path / "scope.xlsx"
    write_report(summary, out)

    workbook = load_workbook(out)
    sheet = workbook["有效期扫描"]
    joined = " ".join(
        str(cell.value) for row in sheet.iter_rows(min_row=2) for cell in row if cell.value
    )
    workbook.close()

    assert "Word 内嵌图片" not in joined
    assert "已跳过重复图片" not in joined


def test_fit_columns_widens_long_reason_and_can_be_turned_off(tmp_path: Path) -> None:
    """判定依据很长时，列宽按内容拉开；关掉后回到固定列宽。"""
    long_reason = "命中规则" * 40
    summary = ScanSummary(results=[make_result("a.png", CertStatus.VALID, reason=long_reason)])
    fitted = tmp_path / "fitted.xlsx"
    fixed = tmp_path / "fixed.xlsx"
    write_report(summary, fitted, fit_columns=True)
    write_report(summary, fixed, fit_columns=False)

    fitted_book = load_workbook(fitted)
    fixed_book = load_workbook(fixed)
    fitted_width = fitted_book.active.column_dimensions["J"].width
    fixed_width = fixed_book.active.column_dimensions["J"].width
    assert fitted_width > fixed_width
    assert fixed_width == 56
    fitted_book.close()
    fixed_book.close()
