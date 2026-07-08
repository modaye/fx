"""本机文档操作：输出路径解析与导航默认项。"""

from __future__ import annotations

from pathlib import Path

from fx.ui.navigation_panel_prefs import (
    DEFAULT_NAVIGATION_ACTION_IDS,
    NAV_MERGE_DOCX,
    NAV_MERGE_PDF,
    NAV_WORD_TO_DOUBLE_PDF,
    NAV_WORD_TO_PDF,
)
from fx.ui.workers.local_document_ops_worker import resolve_local_output_path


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


def test_default_navigation_includes_local_doc_ops() -> None:
    for aid in (
        NAV_WORD_TO_PDF,
        NAV_WORD_TO_DOUBLE_PDF,
        NAV_MERGE_DOCX,
        NAV_MERGE_PDF,
    ):
        assert aid in DEFAULT_NAVIGATION_ACTION_IDS
