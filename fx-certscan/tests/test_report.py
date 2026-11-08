"""Excel 报告测试：默认路径、内容与状态配色。"""

from __future__ import annotations

from datetime import date, datetime
from pathlib import Path

import pytest
from openpyxl import load_workbook

from fx_certscan.report import REPORT_NAME_TEMPLATE, default_report_path, write_report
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
    """报告放在扫描目录的同级，文件名带时间戳。"""
    folder = tmp_path / "证件照片"
    folder.mkdir()

    path = default_report_path(folder, now=datetime(2026, 11, 7, 22, 30, 15))

    assert path.parent == folder.parent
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
    """报告含表头、数据行与汇总行。"""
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
    assert sheet["B1"].value == "文件名"
    assert sheet["C1"].value == "状态"
    assert sheet["B2"].value == "过期.png"
    assert sheet["C2"].value == "已过期"
    assert sheet["D2"].value == "2025-01-01"
    assert sheet["B3"].value == "有效.png"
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


def test_write_report_includes_summary_row(tmp_path: Path) -> None:
    """底部汇总行统计各状态数量。"""
    summary = ScanSummary(
        results=[
            make_result("a.png", CertStatus.EXPIRED, days_left=-1),
            make_result("b.png", CertStatus.URGENT, days_left=5),
            make_result("c.png", CertStatus.PERMANENT),
        ]
    )
    out = tmp_path / "summary.xlsx"
    write_report(summary, out)

    workbook = load_workbook(out)
    sheet = workbook["有效期扫描"]
    texts = [
        str(cell.value)
        for row in sheet.iter_rows(min_col=1, max_col=1)
        for cell in row
        if cell.value and "扫描合计" in str(cell.value)
    ]

    assert texts
    summary_text = texts[0]
    assert "扫描合计：3 张" in summary_text
    assert "已过期：1 张" in summary_text
    assert "即将过期：1 张" in summary_text
    assert "永久有效：1 张" in summary_text
    workbook.close()


def test_write_report_marks_cancelled_scan(tmp_path: Path) -> None:
    """被取消的扫描要在汇总里注明。"""
    summary = ScanSummary(results=[make_result("x.png", CertStatus.VALID)], cancelled=True)
    out = tmp_path / "cancelled.xlsx"
    write_report(summary, out)

    workbook = load_workbook(out)
    sheet = workbook["有效期扫描"]
    joined = " ".join(
        str(cell.value) for row in sheet.iter_rows() for cell in row if cell.value
    )

    assert "中止" in joined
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
    snippet = workbook["有效期扫描"]["H2"].value

    assert len(snippet) <= 301
    assert snippet.endswith("…")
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

    assert sheet["I1"].value == "工作区内路径"
    assert sheet["I2"].value == "证件测试 / 2024年度 / 过期.png"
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
    value = workbook["有效期扫描"]["I2"].value

    assert "\\" not in value
    assert value == "证件测试/2024年度/a.png"
    workbook.close()
