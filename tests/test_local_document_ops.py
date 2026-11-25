"""本机文档操作：输出路径解析与导航默认项。"""

from __future__ import annotations

from pathlib import Path

from fx.ui.navigation_panel_prefs import (
    DEFAULT_NAVIGATION_ACTION_IDS,
    NAV_EXCEL_TO_DOUBLE_PDF,
    NAV_MERGE_DOCX,
    NAV_MERGE_PDF,
    NAV_WORD_TO_DOUBLE_PDF,
    NAV_WORD_TO_PDF,
    NAVIGATION_ACTION_SPECS,
    _normalize_action_ids,
)
from fx.ui.workers.local_document_ops_worker import (
    LocalDocumentOpKind,
    resolve_local_output_path,
)


def test_resolve_local_output_path_unique_when_not_overwrite(tmp_path: Path) -> None:
    existing = tmp_path / "report.pdf"
    existing.write_bytes(b"x")
    out = resolve_local_output_path(existing, overwrite=False)
    assert out != existing
    assert out.name.startswith("report (")
    assert out.suffix == ".pdf"


def test_resolve_local_output_path_overwrite(tmp_path: Path) -> None:
    existing = tmp_path / "report.pdf"
    existing.write_bytes(b"x")
    out = resolve_local_output_path(existing, overwrite=True)
    assert out == existing


def test_default_navigation_includes_merged_office_pdf_ops() -> None:
    for aid in (
        NAV_WORD_TO_PDF,
        NAV_WORD_TO_DOUBLE_PDF,
        NAV_MERGE_DOCX,
        NAV_MERGE_PDF,
    ):
        assert aid in DEFAULT_NAVIGATION_ACTION_IDS
    # 旧「Excel 转双层 PDF」不再作为独立默认项
    assert NAV_EXCEL_TO_DOUBLE_PDF not in DEFAULT_NAVIGATION_ACTION_IDS
    assert NAV_EXCEL_TO_DOUBLE_PDF not in NAVIGATION_ACTION_SPECS


def test_legacy_excel_double_pdf_nav_id_migrates_to_office_double() -> None:
    ids = _normalize_action_ids(
        [NAV_WORD_TO_PDF, NAV_EXCEL_TO_DOUBLE_PDF, NAV_WORD_TO_DOUBLE_PDF],
    )
    assert ids == [NAV_WORD_TO_PDF, NAV_WORD_TO_DOUBLE_PDF]


def test_excel_to_double_pdf_op_kind_aliases_office_double() -> None:
    assert LocalDocumentOpKind.EXCEL_TO_DOUBLE_PDF.value == "excel_to_double_pdf"
    assert LocalDocumentOpKind.WORD_TO_DOUBLE_PDF.value == "word_to_double_pdf"
