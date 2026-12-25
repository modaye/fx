"""本机文件夹扫描：结果落在「证件扫描结果」，表内没有汇总文字。"""

from __future__ import annotations

from datetime import date
from pathlib import Path

from openpyxl import load_workbook

from fx.features.certificates.infrastructure.local_folder import extract_local_folder, scan_local_folder
from fx_certscan.cert_profile import default_profile_set
from fx_certscan.report import RESULT_FOLDER_NAME
from fx_certscan.rules import RuleSet

TODAY = date(2026, 11, 7)


def _ocr_expired(_data: bytes) -> list[dict]:
    return [
        {"box": [[0, 0], [400, 0], [400, 30], [0, 30]], "score": 0.95, "text": "某某证书"},
        {
            "box": [[0, 40], [400, 40], [400, 70], [0, 70]],
            "score": 0.96,
            "text": "有效期至：2025年12月31日",
        },
    ]


def _ocr_builder(_data: bytes) -> list[dict]:
    lines = (
        "一级建造师注册证书",
        "姓名：李四",
        "聘用企业：某某建设有限公司",
    )
    rows = []
    for index, text in enumerate(lines):
        top = index * 24
        rows.append(
            {
                "box": [[0, top], [360, top], [360, top + 20], [0, top + 20]],
                "score": 0.95,
                "text": text,
            }
        )
    return rows


def test_scan_writes_excel_into_result_folder(tmp_path: Path) -> None:
    folder = tmp_path / "证件"
    folder.mkdir()
    (folder / "过期.png").write_bytes(b"png")
    nested = folder / RESULT_FOLDER_NAME
    nested.mkdir()
    (nested / "旧图.png").write_bytes(b"old")

    result = scan_local_folder(folder, RuleSet(), ocr=_ocr_expired, today=TODAY, include_docx=False)

    assert result.total == 1
    assert result.expired_count == 1
    assert result.report_local_path is not None
    assert result.report_local_path.parent == tmp_path / RESULT_FOLDER_NAME
    workbook = load_workbook(result.report_local_path)
    sheet = workbook["有效期扫描"]
    joined = " ".join(str(cell.value) for row in sheet.iter_rows() for cell in row if cell.value)
    workbook.close()
    assert "扫描合计" not in joined
    assert sheet_has_border(result.report_local_path)


def test_extract_writes_typed_workbook(tmp_path: Path) -> None:
    folder = tmp_path / "材料"
    folder.mkdir()
    (folder / "建造师.png").write_bytes(b"png")

    result = extract_local_folder(
        folder,
        ocr=_ocr_builder,
        profiles=default_profile_set(),
        rule_set=RuleSet(),
        today=TODAY,
        include_docx=False,
        stamp="20261117_1200",
    )

    assert result.file_count == 1
    target = Path(result.info_files[0].file_name)
    assert target.parent == tmp_path / RESULT_FOLDER_NAME
    assert target.name.startswith("建造师证_")
    workbook = load_workbook(target)
    joined = " ".join(
        str(cell.value) for row in workbook.active.iter_rows() for cell in row if cell.value
    )
    workbook.close()
    assert "李四" in joined
    assert "共提取" not in joined


def sheet_has_border(path: Path) -> bool:
    workbook = load_workbook(path)
    style = workbook.active["B2"].border.left.style
    height = workbook.active.row_dimensions[2].height
    workbook.close()
    return style == "thin" and height == 20
