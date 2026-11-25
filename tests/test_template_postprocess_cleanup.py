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


def test_postprocess_keeps_flowchart_under_caption_style(tmp_path: Path) -> None:
    """
    「表格标题」样式下的无字流程图段不得被空标题清理删掉。

    真实标书子文档里，Visio/OLE 流程图常落在 ``表格标题*`` 段落：无可见文字，
    但样式名含「标题」。旧逻辑把它当空标题删除，生成结果会丢流程图。
    """
    from docx.oxml import OxmlElement
    from docx.oxml.ns import qn

    from fx.services.template_engine.postprocess import (
        _is_structurally_blank_paragraph,
        apply_postprocess,
    )

    doc = Document()
    doc.add_paragraph("2）施工流程")

    caption_style_name = "表格标题"
    try:
        style = doc.styles.add_style(caption_style_name, 1)  # WD_STYLE_TYPE.PARAGRAPH == 1
    except ValueError:
        style = doc.styles[caption_style_name]
    style.font.bold = True

    flow = doc.add_paragraph(style=caption_style_name)
    run = flow.add_run()
    # VML 落在非 w: 命名空间；即便没有 w:object，白名单判空也应保留。
    ole = OxmlElement("w:object")
    shape = OxmlElement("v:shape")
    shape.set("style", "width:100pt;height:60pt")
    imagedata = OxmlElement("v:imagedata")
    imagedata.set(qn("r:id"), "rId999")
    shape.append(imagedata)
    ole.append(shape)
    run._r.append(ole)

    foreign_only = doc.add_paragraph(style=caption_style_name)
    foreign_run = foreign_only.add_run()
    alone = OxmlElement("v:shape")
    alone.set("style", "width:10pt;height:10pt")
    foreign_run._r.append(alone)

    title = doc.add_paragraph("悬索封网跨越架施工流程图", style=caption_style_name)
    for run in title.runs:
        run.bold = True
    doc.add_heading("", level=1)  # 仍应删除的真正空标题
    doc.add_paragraph("正文")

    assert not is_heading_paragraph(flow)
    assert not is_heading_paragraph(title)
    assert not _is_structurally_blank_paragraph(flow)
    assert not _is_structurally_blank_paragraph(foreign_only)

    apply_postprocess(doc, [])

    texts = [p.text.strip() for p in doc.paragraphs]
    assert "2）施工流程" in texts
    assert "悬索封网跨越架施工流程图" in texts
    assert "正文" in texts
    assert any(p._element.xpath(".//w:object") for p in doc.paragraphs)
    assert any(
        e.tag.endswith("}shape")
        for p in doc.paragraphs
        for e in p._element.iter()
        if isinstance(e.tag, str)
    )
    bold_caption = next(p for p in doc.paragraphs if p.text.strip() == "悬索封网跨越架施工流程图")
    assert any(run.bold for run in bold_caption.runs)
    headings = [p for p in doc.paragraphs if is_heading_paragraph(p)]
    assert all(p.text.strip() for p in headings)


def test_unknown_run_content_is_never_treated_as_blank() -> None:
    """未知 w: run 子节点必须 fail-closed：宁可留空行，不可当空白删掉。"""
    from docx.oxml import OxmlElement

    from fx.services.template_engine.postprocess import (
        _is_structurally_blank_paragraph,
        collapse_extra_empty_paragraphs,
    )

    doc = Document()
    holder = doc.add_paragraph()
    run = holder.add_run()
    run._r.append(OxmlElement("w:customXml"))

    assert not _is_structurally_blank_paragraph(holder)
    collapse_extra_empty_paragraphs(doc, max_empty=0)
    assert any(p._element.xpath(".//*[local-name()='customXml']") for p in doc.paragraphs)
