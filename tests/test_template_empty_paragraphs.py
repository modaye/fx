"""TemplateEngineService：连续空白段落压缩语义（最大保留 N 行）。"""

from __future__ import annotations

from docx import Document

from fx.services.template_engine_service import TemplateEngineService


def _doc_with_consecutive_empty_paragraphs(count: int) -> Document:
    doc = Document()
    doc.add_paragraph("正文")
    for _ in range(count):
        doc.add_paragraph("")
    doc.add_paragraph("结尾")
    return doc


def test_collapse_keeps_at_most_max_empty_blank_lines() -> None:
    svc = TemplateEngineService()
    doc = _doc_with_consecutive_empty_paragraphs(6)
    changed = svc._collapse_extra_empty_paragraphs(doc, max_empty=3)
    assert changed is True
    bodies = [p.text for p in doc.paragraphs]
    assert bodies[0] == "正文"
    assert bodies[-1] == "结尾"
    blank_run = bodies[1:-1]
    assert len(blank_run) == 3
    assert all(t == "" for t in blank_run)


def test_collapse_max_zero_removes_all_blank_lines() -> None:
    svc = TemplateEngineService()
    doc = _doc_with_consecutive_empty_paragraphs(2)
    changed = svc._collapse_extra_empty_paragraphs(doc, max_empty=0)
    assert changed is True
    assert [p.text for p in doc.paragraphs] == ["正文", "结尾"]
