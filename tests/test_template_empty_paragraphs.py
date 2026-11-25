"""模板引擎：连续空白段落压缩语义（最大保留 N 行）、封面保留与模板缓存复用。"""

from __future__ import annotations

from pathlib import Path

from docx import Document
from docxtpl import DocxTemplate

from fx.services.template_engine import prepare as template_prepare_module
from fx.services.template_engine.postprocess import (
    collapse_extra_empty_paragraphs,
    paragraph_ends_page,
)
from fx.services.template_engine.service import TemplateEngineService


def _doc_with_consecutive_empty_paragraphs(count: int) -> Document:
    doc = Document()
    doc.add_paragraph("正文")
    for _ in range(count):
        doc.add_paragraph("")
    doc.add_paragraph("结尾")
    return doc


def test_collapse_keeps_at_most_max_empty_blank_lines() -> None:
    doc = _doc_with_consecutive_empty_paragraphs(6)
    changed = collapse_extra_empty_paragraphs(doc, max_empty=3)
    assert changed is True
    bodies = [p.text for p in doc.paragraphs]
    assert bodies[0] == "正文"
    assert bodies[-1] == "结尾"
    blank_run = bodies[1:-1]
    assert len(blank_run) == 3
    assert all(t == "" for t in blank_run)


def test_collapse_max_zero_removes_all_blank_lines() -> None:
    doc = _doc_with_consecutive_empty_paragraphs(2)
    changed = collapse_extra_empty_paragraphs(doc, max_empty=0)
    assert changed is True
    assert [p.text for p in doc.paragraphs] == ["正文", "结尾"]


def test_collapse_keeps_cover_blank_lines_before_first_page_break() -> None:
    """封面（第一个分页符之前）的空行全部保留；分页之后仍最多保留 3 行。"""
    from docx.enum.text import WD_BREAK

    doc = Document()
    doc.add_paragraph("封面标题")
    for _ in range(8):
        doc.add_paragraph("")
    break_p = doc.add_paragraph()
    break_p.add_run().add_break(WD_BREAK.PAGE)
    doc.add_paragraph("正文")
    for _ in range(6):
        doc.add_paragraph("")
    doc.add_paragraph("结尾")

    changed = collapse_extra_empty_paragraphs(doc, max_empty=3)
    assert changed is True

    paragraphs = list(doc.paragraphs)
    break_idx = next(i for i, p in enumerate(paragraphs) if paragraph_ends_page(p))
    before = [p.text for p in paragraphs[:break_idx]]
    assert before == ["封面标题", *([""] * 8)]
    after = [p.text for p in paragraphs[break_idx + 1 :]]
    assert after == ["正文", "", "", "", "结尾"]


def test_collapse_keeps_cover_blank_lines_before_next_page_section_break() -> None:
    """封面以「下一页」分节符结束时，分节符之前的空行同样保留。"""
    from docx.oxml import OxmlElement
    from docx.oxml.ns import qn

    doc = Document()
    doc.add_paragraph("封面")
    for _ in range(5):
        doc.add_paragraph("")
    boundary = doc.add_paragraph()
    sect = OxmlElement("w:sectPr")
    sect_type = OxmlElement("w:type")
    sect_type.set(qn("w:val"), "nextPage")
    sect.append(sect_type)
    boundary._p.get_or_add_pPr().append(sect)
    doc.add_paragraph("正文")
    for _ in range(5):
        doc.add_paragraph("")
    doc.add_paragraph("结尾")

    changed = collapse_extra_empty_paragraphs(doc, max_empty=3)
    assert changed is True
    paragraphs = list(doc.paragraphs)
    break_idx = next(i for i, p in enumerate(paragraphs) if paragraph_ends_page(p))
    assert [p.text for p in paragraphs[:break_idx]] == ["封面", *([""] * 5)]
    assert [p.text for p in paragraphs[break_idx + 1 :]] == ["正文", "", "", "", "结尾"]


def test_same_template_is_read_from_disk_once(tmp_path: Path, monkeypatch) -> None:
    """同一份模板连续渲染两行时，磁盘只读一次。"""
    template = tmp_path / "tpl.docx"
    doc = Document()
    doc.add_paragraph("{{name}}")
    doc.save(template)

    reads = {"n": 0}
    parses = {"n": 0}
    patches = {"n": 0}
    original_read = Path.read_bytes
    original_document = template_prepare_module.Document
    original_patch = DocxTemplate.patch_xml

    def counted(self: Path) -> bytes:
        if self.resolve() == template.resolve():
            reads["n"] += 1
        return original_read(self)

    def counted_document(source: object) -> Document:
        parses["n"] += 1
        return original_document(source)

    def counted_patch(self: DocxTemplate, xml: str) -> str:
        patches["n"] += 1
        return original_patch(self, xml)

    monkeypatch.setattr(Path, "read_bytes", counted)
    monkeypatch.setattr(template_prepare_module, "Document", counted_document)
    monkeypatch.setattr(DocxTemplate, "patch_xml", counted_patch)
    svc = TemplateEngineService()
    svc.render_document(template, {"name": "甲"}, tmp_path / "a.docx")
    prepared_patches = patches["n"]
    svc.render_document(template, {"name": "乙"}, tmp_path / "b.docx")
    assert reads["n"] == 1
    assert parses["n"] == 1
    assert prepared_patches > 0
    assert patches["n"] == prepared_patches
    assert Document(tmp_path / "a.docx").paragraphs[0].text == "甲"
    assert Document(tmp_path / "b.docx").paragraphs[0].text == "乙"


def test_header_placeholder_is_filled_from_cached_template(tmp_path: Path) -> None:
    template = tmp_path / "tpl.docx"
    doc = Document()
    doc.sections[0].header.paragraphs[0].text = "页眉 {{title}}"
    doc.add_paragraph("正文 {{name}}")
    doc.save(template)

    svc = TemplateEngineService()
    assert svc.extract_variables(template) >= {"title", "name"}
    output = tmp_path / "out.docx"
    svc.render_document(template, {"title": "封面", "name": "甲"}, output)
    saved = Document(output)
    assert saved.paragraphs[0].text == "正文 甲"
    assert saved.sections[0].header.paragraphs[0].text == "页眉 封面"


def test_render_collapses_blank_lines_before_save(tmp_path: Path) -> None:
    """生成时一行空白也删除，并在第一次保存前完成。"""
    template = tmp_path / "tpl.docx"
    doc = Document()
    doc.add_paragraph("正文")
    for _ in range(6):
        doc.add_paragraph("")
    doc.add_paragraph("结尾")
    doc.save(template)

    output = tmp_path / "out.docx"
    TemplateEngineService().render_document(template, {}, output)
    bodies = [paragraph.text for paragraph in Document(output).paragraphs]
    assert bodies == ["正文", "结尾"]
