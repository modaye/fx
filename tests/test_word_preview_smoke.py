"""Word 嵌入预览冒烟：真实 DOCX → 比较 → 预览页与高亮框。"""

from __future__ import annotations

from pathlib import Path

import pytest
from docx import Document

from fx.features.document_ops.infrastructure.word_compare import (
    WordCompareUnavailableError,
    build_embedded_preview,
    compare_docx_paths,
    ensure_word_diff_available,
)


def _write_docx(path: Path, paragraphs: list[str]) -> None:
    doc = Document()
    for text in paragraphs:
        doc.add_paragraph(text)
    doc.save(path)


def test_embedded_preview_highlights_changed_paragraph(tmp_path: Path) -> None:
    try:
        ensure_word_diff_available()
    except WordCompareUnavailableError:
        pytest.skip("fx_word_diff 未安装")

    left = tmp_path / "left.docx"
    right = tmp_path / "right.docx"
    _write_docx(left, ["甲方名称", "付款方式为电汇", "其它条款不变"])
    _write_docx(right, ["甲方名称", "付款方式为银行转账", "其它条款不变"])

    report = compare_docx_paths(left, right)
    assert not report.identical
    assert report.changed >= 1

    preview = build_embedded_preview(left, right)
    assert preview.pages, "应至少光栅化一页"
    assert any(page.side == "left" for page in preview.pages)
    assert any(page.side == "right" for page in preview.pages)
    assert preview.boxes, "变更应绑定到高亮框"
    assert all(box.w > 0 and box.h > 0 for box in preview.boxes)
    assert any(box.kind == "removed" for box in preview.boxes)
    assert any(box.kind == "added" for box in preview.boxes)
