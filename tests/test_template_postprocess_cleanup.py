"""模板生成后清洗：空标题、空白页（分页符）。"""

from __future__ import annotations

from pathlib import Path

from docx import Document
from docx.enum.text import WD_BREAK

from fx.services.template_engine.postprocess import (
    is_heading_paragraph,
    is_page_break_only_paragraph,
    is_toc_or_field_paragraph,
    postprocess_document,
)


def _add_heading(doc: Document, text: str, level: int = 1):
    return doc.add_heading(text, level=level)


def test_postprocess_removes_empty_and_number_only_headings(tmp_path: Path) -> None:
    doc = Document()
    _add_heading(doc, "有内容的标题", 1)
    empty_h = _add_heading(doc, "", 1)
    assert empty_h.text.strip() == ""
    _add_heading(doc, "1.1", 2)
    doc.add_paragraph("正文")
    path = tmp_path / "headings.docx"
    doc.save(path)

    postprocess_document(path, [])

    out = Document(str(path))
    texts = [p.text.strip() for p in out.paragraphs if p.text.strip()]
    assert "有内容的标题" in texts
    assert "正文" in texts
    assert "" not in [p.text.strip() for p in out.paragraphs if is_heading_paragraph(p)]
    assert "1.1" not in texts


def test_postprocess_removes_consecutive_page_break_blank_pages(tmp_path: Path) -> None:
    doc = Document()
    doc.add_paragraph("第一页")
    p1 = doc.add_paragraph()
    run1 = p1.add_run()
    run1.add_break(WD_BREAK.PAGE)
    p2 = doc.add_paragraph()
    run2 = p2.add_run()
    run2.add_break(WD_BREAK.PAGE)
    doc.add_paragraph("第二页")
    path = tmp_path / "blank_pages.docx"
    doc.save(path)

    before = Document(str(path))
    breaks_before = sum(
        1 for p in before.paragraphs if is_page_break_only_paragraph(p)
    )
    assert breaks_before >= 2

    postprocess_document(path, [])

    after = Document(str(path))
    breaks_after = sum(
        1 for p in after.paragraphs if is_page_break_only_paragraph(p)
    )
    assert breaks_after == 1
    texts = [p.text.strip() for p in after.paragraphs if p.text.strip()]
    assert texts == ["第一页", "第二页"]


def test_postprocess_removes_leading_page_break(tmp_path: Path) -> None:
    doc = Document()
    p0 = doc.add_paragraph()
    p0.add_run().add_break(WD_BREAK.PAGE)
    doc.add_paragraph("正文")
    path = tmp_path / "leading_break.docx"
    doc.save(path)

    postprocess_document(path, [])

    out = Document(str(path))
    assert not any(is_page_break_only_paragraph(p) for p in out.paragraphs)
    assert [p.text.strip() for p in out.paragraphs if p.text.strip()] == ["正文"]


def test_postprocess_preserves_toc_field_structure(tmp_path: Path) -> None:
    """清洗不得拆掉目录域：保留 fldChar/instrText，否则会出现可见 TOC 指令且无「更新域」。"""
    from docx.oxml import OxmlElement
    from docx.oxml.ns import qn

    doc = Document()
    doc.add_heading("目录", level=1)
    p = doc.add_paragraph()

    def _run_with(*children):
        run = p.add_run()
        for child in children:
            run._r.append(child)
        return run

    begin = OxmlElement("w:fldChar")
    begin.set(qn("w:fldCharType"), "begin")
    _run_with(begin)

    instr = OxmlElement("w:instrText")
    instr.set(qn("xml:space"), "preserve")
    instr.text = ' TOC \\o "1-4" \\h \\z \\u '
    _run_with(instr)

    sep = OxmlElement("w:fldChar")
    sep.set(qn("w:fldCharType"), "separate")
    _run_with(sep)

    # 域结果区：空段 + outlineLvl（旧逻辑会当空标题删掉，从而拆域）
    result = doc.add_paragraph()
    pPr = result._p.get_or_add_pPr()
    outline = OxmlElement("w:outlineLvl")
    outline.set(qn("w:val"), "0")
    pPr.append(outline)

    end = OxmlElement("w:fldChar")
    end.set(qn("w:fldCharType"), "end")
    end_run = result.add_run()
    end_run._r.append(end)

    doc.add_heading("", level=1)  # 仍应删除的真正空标题
    doc.add_paragraph("正文")
    path = tmp_path / "toc_field.docx"
    doc.save(path)

    postprocess_document(path, [])

    out = Document(str(path))
    body_xml = out.element.body.xml
    assert "w:fldChar" in body_xml
    assert "instrText" in body_xml or "w:instrText" in body_xml
    assert 'TOC \\o "1-4"' in body_xml or "TOC" in body_xml
    # 真正空标题应被删掉
    headings = [p for p in out.paragraphs if is_heading_paragraph(p)]
    assert all(p.text.strip() for p in headings if not is_toc_or_field_paragraph(p))
