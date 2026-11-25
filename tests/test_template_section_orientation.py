"""回归测试：模板中的分节（横向页）必须在渲染与清洗后存活。

历史缺陷：``collapse_extra_empty_paragraphs`` 只按 ``paragraph.text`` 判空。
Word 把分节符存放在段落属性 ``w:pPr/w:sectPr`` 里，而承载它的段落往往没有任何文字。
一旦被当成空行删除，该节的纸张方向、纸张大小、页边距与页眉页脚引用随之丢失，
表现为「模板里的横向页生成后变成纵向」。同类风险也存在于空标题清理与空白页清理。
"""

from __future__ import annotations

from pathlib import Path

import pytest
from docx import Document
from docx.enum.section import WD_ORIENT, WD_SECTION
from docx.enum.text import WD_BREAK

from fx.services.template_engine.postprocess import (
    apply_postprocess,
    collapse_extra_empty_paragraphs,
    remove_blank_pages,
    remove_empty_headings,
)
from fx.services.template_engine.service import TemplateEngineService

# 供断言使用的分节特征：(方向, 纸张宽, 纸张高)
_SectionShape = tuple[str, int, int]


def _build_template(path: Path) -> Document:
    """构造「纵向封面 → 纵向正文 → 横向图表 → 纵向附录」四节模板。"""
    doc = Document()
    doc.add_paragraph("封面 {{项目名称}}")

    doc.add_section(WD_SECTION.NEW_PAGE)
    doc.add_paragraph("正文 {{项目名称}}")

    landscape = doc.add_section(WD_SECTION.NEW_PAGE)
    landscape.orientation = WD_ORIENT.LANDSCAPE
    landscape.page_width, landscape.page_height = landscape.page_height, landscape.page_width
    doc.add_paragraph("横向表格 {{项目名称}}")

    doc.add_section(WD_SECTION.NEW_PAGE)
    doc.add_paragraph("附录 {{项目名称}}")

    path.parent.mkdir(parents=True, exist_ok=True)
    doc.save(path)
    return doc


def _orientations(path: Path) -> list[str]:
    return [section.orientation.name for section in Document(str(path)).sections]


def _section_shapes(path: Path) -> list[_SectionShape]:
    """每节的（方向, 宽, 高），用于逐节比对页面设置是否被原样保留。"""
    return [
        (section.orientation.name, int(section.page_width), int(section.page_height))
        for section in Document(str(path)).sections
    ]


def _section_break_paragraph_count(doc: Document) -> int:
    return len(doc.element.body.xpath(".//w:pPr/w:sectPr"))


def test_section_break_paragraph_is_not_treated_as_blank_line() -> None:
    """承载分节符的空段落不能算空行；删除即等于删除该节页面设置。"""
    doc = Document()
    doc.add_paragraph("第一节")
    doc.add_section(WD_SECTION.NEW_PAGE)
    doc.add_paragraph("第二节")

    assert _section_break_paragraph_count(doc) >= 1
    assert collapse_extra_empty_paragraphs(doc, max_empty=0) is False
    assert _section_break_paragraph_count(doc) >= 1


def test_collapse_keeps_landscape_section_orientation() -> None:
    """清洗后横向节仍然是横向，且纵向节数量不变。"""
    doc = Document()
    doc.add_paragraph("纵向")
    landscape = doc.add_section(WD_SECTION.NEW_PAGE)
    landscape.orientation = WD_ORIENT.LANDSCAPE
    landscape.page_width, landscape.page_height = landscape.page_height, landscape.page_width
    doc.add_paragraph("横向")
    doc.add_paragraph("")
    doc.add_paragraph("")

    assert collapse_extra_empty_paragraphs(doc, max_empty=0) is True
    orientations = [section.orientation.name for section in doc.sections]
    assert orientations == ["PORTRAIT", "LANDSCAPE"]
    assert doc.sections[1].page_width > doc.sections[1].page_height


def test_remove_blank_pages_keeps_section_break_paragraph() -> None:
    """分节符段落即使同时带分页符，也不按「空白页」删除。"""
    doc = Document()
    boundary = doc.add_paragraph()
    boundary.add_run().add_break(WD_BREAK.PAGE)
    sect = doc.add_section(WD_SECTION.NEW_PAGE)
    sect.orientation = WD_ORIENT.LANDSCAPE
    sect.page_width, sect.page_height = sect.page_height, sect.page_width
    doc.add_paragraph("横向内容")

    remove_blank_pages(doc)
    remove_empty_headings(doc)

    assert _section_break_paragraph_count(doc) >= 1
    assert "LANDSCAPE" in [section.orientation.name for section in doc.sections]


@pytest.mark.parametrize("cleanup", [remove_empty_headings, remove_blank_pages])
def test_other_cleanup_steps_keep_section_breaks(cleanup) -> None:
    doc = Document()
    doc.add_paragraph("正文")
    landscape = doc.add_section(WD_SECTION.NEW_PAGE)
    landscape.orientation = WD_ORIENT.LANDSCAPE
    landscape.page_width, landscape.page_height = landscape.page_height, landscape.page_width
    doc.add_paragraph("横向")
    before = _section_break_paragraph_count(doc)

    cleanup(doc)

    assert _section_break_paragraph_count(doc) == before


def test_apply_postprocess_keeps_all_sections() -> None:
    doc = Document()
    doc.add_paragraph("封面")
    landscape = doc.add_section(WD_SECTION.NEW_PAGE)
    landscape.orientation = WD_ORIENT.LANDSCAPE
    landscape.page_width, landscape.page_height = landscape.page_height, landscape.page_width
    doc.add_paragraph("横向")
    doc.add_section(WD_SECTION.NEW_PAGE)
    doc.add_paragraph("纵向")
    before = [section.orientation.name for section in doc.sections]

    apply_postprocess(doc, [])

    assert [section.orientation.name for section in doc.sections] == before


def test_render_document_preserves_landscape_section(tmp_path: Path) -> None:
    """端到端：模板含横向分节时，生成的文档仍保留同样的分节页面设置。"""
    template = tmp_path / "tpl.docx"
    _build_template(template)
    expected = _section_shapes(template)
    assert [shape[0] for shape in expected].count("LANDSCAPE") >= 1

    output = tmp_path / "out.docx"
    TemplateEngineService().render_document(
        template,
        {"项目名称": "某某某建设有限公司"},
        output,
        subdoc_fields=set(),
        workspace_root=tmp_path,
        table_row_keywords=[],
    )

    assert _orientations(output) == [shape[0] for shape in expected]
    assert _section_shapes(output) == expected

    landscape_section = next(
        section for section in Document(str(output)).sections
        if section.orientation is WD_ORIENT.LANDSCAPE
    )
    assert landscape_section.page_width > landscape_section.page_height


def test_render_document_keeps_blank_line_cleanup(tmp_path: Path) -> None:
    """修复不能误伤原有能力：普通连续空行仍会被压缩掉。"""
    template = tmp_path / "tpl.docx"
    doc = Document()
    doc.add_paragraph("正文 {{项目名称}}")
    for _ in range(5):
        doc.add_paragraph("")
    doc.add_paragraph("结尾")
    doc.save(template)

    output = tmp_path / "out.docx"
    TemplateEngineService().render_document(
        template,
        {"项目名称": "甲"},
        output,
        subdoc_fields=set(),
        workspace_root=tmp_path,
        table_row_keywords=[],
    )

    texts = [paragraph.text for paragraph in Document(str(output)).paragraphs]
    assert texts == ["正文 甲", "结尾"]
