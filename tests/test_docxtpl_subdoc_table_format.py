"""子文档表格：居中样式、行距和「重新开始于 1」的编号在合并后保持原样。"""

from __future__ import annotations

import re
import zipfile
from pathlib import Path

from docx import Document
from docx.enum.style import WD_STYLE_TYPE
from docx.enum.text import WD_ALIGN_PARAGRAPH
from docx.opc.constants import CONTENT_TYPE as CT
from docx.opc.constants import RELATIONSHIP_TYPE as RT
from docx.opc.packuri import PackURI
from docx.oxml import parse_xml
from docx.oxml.ns import qn
from docx.parts.numbering import NumberingPart
from docx.shared import Pt
from docxtpl import DocxTemplate

_W = "http://schemas.openxmlformats.org/wordprocessingml/2006/main"


def _add_table_styles(doc: Document) -> None:
    """主模板和子文档使用同名样式，才能走到 preserve_styles 的合并分支。"""
    header = doc.styles.add_style("居中表头", WD_STYLE_TYPE.PARAGRAPH)
    header.font.size = Pt(9)
    header.paragraph_format.alignment = WD_ALIGN_PARAGRAPH.CENTER
    header.paragraph_format.line_spacing = 1.0

    body = doc.styles.add_style("正文格", WD_STYLE_TYPE.PARAGRAPH)
    body.font.size = Pt(11)
    body.paragraph_format.line_spacing = 1.5


def _ensure_numbering_part(doc: Document) -> NumberingPart:
    try:
        return doc.part.numbering_part
    except KeyError:
        part = NumberingPart(
            PackURI("/word/numbering.xml"),
            CT.WML_NUMBERING,
            parse_xml(f'<w:numbering xmlns:w="{_W}"/>'),
            doc.part.package,
        )
        doc.part.relate_to(part, RT.NUMBERING)
        return part


def _add_restarting_lists(doc: Document) -> None:
    """两套各自从 1 开始的编号，对应 Word「重新开始于 1」。"""
    part = _ensure_numbering_part(doc)
    root = part.element
    for abstract_id, nsid, num_id in ((0, "AAAA0001", 1), (1, "AAAA0002", 2)):
        root.append(
            parse_xml(
                f'<w:abstractNum w:abstractNumId="{abstract_id}" xmlns:w="{_W}">'
                f'<w:nsid w:val="{nsid}"/>'
                '<w:multiLevelType w:val="singleLevel"/>'
                '<w:lvl w:ilvl="0">'
                '<w:start w:val="1"/>'
                '<w:numFmt w:val="decimal"/>'
                '<w:lvlText w:val="%1."/>'
                '<w:lvlJc w:val="left"/>'
                "</w:lvl>"
                "</w:abstractNum>"
            )
        )
        root.append(
            parse_xml(
                f'<w:num w:numId="{num_id}" xmlns:w="{_W}">'
                f'<w:abstractNumId w:val="{abstract_id}"/>'
                "</w:num>"
            )
        )


def _bind_list(paragraph, num_id: int) -> None:
    paragraph._p.get_or_add_pPr().append(
        parse_xml(
            f'<w:numPr xmlns:w="{_W}">'
            f'<w:ilvl w:val="0"/><w:numId w:val="{num_id}"/>'
            "</w:numPr>"
        )
    )


def _write_raw_subdoc_slot(path: Path, var_name: str) -> None:
    """把占位段落换成裸 Jinja，子文档的表格才能作为正文块插入。"""
    with zipfile.ZipFile(path, "r") as zin:
        xml = zin.read("word/document.xml").decode("utf-8")
        others = {
            name: zin.read(name) for name in zin.namelist() if name != "word/document.xml"
        }
    xml = re.sub(
        r"<w:p[^>]*>.*?\{\{PLACEHOLDER\}\}.*?</w:p>",
        "{{ %s}}" % var_name,
        xml,
        count=1,
        flags=re.S,
    )
    with zipfile.ZipFile(path, "w") as zout:
        for name, data in others.items():
            zout.writestr(name, data)
        zout.writestr("word/document.xml", xml.encode("utf-8"))


def _num_id(paragraph) -> str | None:
    values = paragraph._p.xpath("./w:pPr/w:numPr/w:numId/@w:val")
    return str(values[0]) if values else None


def test_subdoc_table_keeps_center_spacing_and_restarts(tmp_path: Path) -> None:
    """表头保持居中和单倍行距；表头不带编号；两套列表仍各自从 1 开始。"""
    sub_path = tmp_path / "sub.docx"
    sub = Document()
    _add_table_styles(sub)
    _add_restarting_lists(sub)
    table = sub.add_table(rows=2, cols=2)
    header = table.cell(0, 0).paragraphs[0]
    header.style = sub.styles["居中表头"]
    header.text = "序号"
    first = table.cell(1, 0).paragraphs[0]
    first.style = sub.styles["正文格"]
    first.text = "措施甲"
    _bind_list(first, 1)
    second = table.cell(1, 1).paragraphs[0]
    second.style = sub.styles["正文格"]
    second.text = "措施乙"
    _bind_list(second, 2)
    sub.save(sub_path)

    master_path = tmp_path / "master.docx"
    master = Document()
    _add_table_styles(master)
    master.add_paragraph("{{PLACEHOLDER}}")
    master.save(master_path)
    _write_raw_subdoc_slot(master_path, "子文档")

    tpl = DocxTemplate(str(master_path))
    tpl.render({"子文档": tpl.new_subdoc(str(sub_path))})
    out = tmp_path / "out.docx"
    tpl.save(str(out))

    result = Document(str(out))
    merged = result.tables[0]
    header_para = merged.cell(0, 0).paragraphs[0]
    assert header_para.text == "序号"
    assert header_para.style.name.startswith("居中表头")
    assert header_para.style.font.size == Pt(9)
    assert header_para.style.paragraph_format.alignment == WD_ALIGN_PARAGRAPH.CENTER
    assert header_para.style.paragraph_format.line_spacing == 1.0
    assert _num_id(header_para) is None

    left = merged.cell(1, 0).paragraphs[0]
    right = merged.cell(1, 1).paragraphs[0]
    assert left.style.name.startswith("正文格")
    assert left.style.paragraph_format.line_spacing == 1.5
    left_num = _num_id(left)
    right_num = _num_id(right)
    assert left_num and right_num and left_num != right_num

    numbering = result.part.numbering_part.element
    for num_id in (left_num, right_num):
        nums = numbering.xpath(f'.//w:num[@w:numId="{num_id}"]')
        assert nums, f"合并后缺少 numId={num_id}"
        abstract_id = nums[0].xpath("./w:abstractNumId/@w:val")[0]
        start = numbering.xpath(
            f'.//w:abstractNum[@w:abstractNumId="{abstract_id}"]'
            '/w:lvl[@w:ilvl="0"]/w:start/@w:val'
        )
        assert start == ["1"]


def _render(tmp_path: Path, sub: Document, master: Document) -> Document:
    sub_path = tmp_path / "sub.docx"
    master_path = tmp_path / "master.docx"
    sub.save(sub_path)
    master.add_paragraph("{{PLACEHOLDER}}")
    master.save(master_path)
    _write_raw_subdoc_slot(master_path, "子文档")
    tpl = DocxTemplate(str(master_path))
    tpl.render({"子文档": tpl.new_subdoc(str(sub_path))})
    out = tmp_path / "out.docx"
    tpl.save(str(out))
    return Document(str(out))


def _set_normal(doc: Document, alignment, line_spacing: float, size) -> None:
    normal = doc.styles["Normal"]
    normal.paragraph_format.alignment = alignment
    normal.paragraph_format.line_spacing = line_spacing
    normal.font.size = size


def _drop_paragraph_style(paragraph) -> None:
    p_pr = paragraph._p.get_or_add_pPr()
    p_style = p_pr.find(qn("w:pStyle"))
    if p_style is not None:
        p_pr.remove(p_style)


def _paragraph_with(doc: Document, text: str):
    for paragraph in doc.paragraphs:
        if text in paragraph.text:
            return paragraph
    raise AssertionError(f"找不到段落：{text}")


def _set_line_pitch(doc: Document, line_pitch: str) -> None:
    settings = doc.part.part_related_by(RT.SETTINGS).element
    grids = settings.findall(qn("w:docGrid"))
    if grids:
        grids[0].set(qn("w:linePitch"), line_pitch)
        grids[0].set(qn("w:type"), "lines")
        return
    settings.append(
        parse_xml(
            f'<w:docGrid xmlns:w="{_W}" w:type="lines" w:linePitch="{line_pitch}"/>'
        )
    )


def test_unstyled_paragraph_keeps_subdoc_normal_format(tmp_path: Path) -> None:
    """没写样式的段落保持子文档正文的居中、单倍行距和字号。"""
    sub = Document()
    _set_normal(sub, WD_ALIGN_PARAGRAPH.CENTER, 1.0, Pt(9))
    bare = sub.add_paragraph("未指定样式")
    _drop_paragraph_style(bare)

    master = Document()
    _set_normal(master, WD_ALIGN_PARAGRAPH.LEFT, 1.5, Pt(16))
    result = _render(tmp_path, sub, master)

    paragraph = _paragraph_with(result, "未指定样式")
    assert paragraph.alignment == WD_ALIGN_PARAGRAPH.CENTER
    assert paragraph.paragraph_format.line_spacing == 1.0
    assert paragraph.runs[0].font.size == Pt(9)


def test_style_based_on_normal_keeps_subdoc_normal_format(tmp_path: Path) -> None:
    """同名样式自己没写对齐和行距时，仍沿用子文档正文，而不是主模板正文。"""
    sub = Document()
    _set_normal(sub, WD_ALIGN_PARAGRAPH.CENTER, 1.0, Pt(9))
    note = sub.styles.add_style("说明", WD_STYLE_TYPE.PARAGRAPH)
    note.base_style = sub.styles["Normal"]
    sub.add_paragraph("靠正文继承", style="说明")

    master = Document()
    _set_normal(master, WD_ALIGN_PARAGRAPH.LEFT, 1.5, Pt(16))
    master_note = master.styles.add_style("说明", WD_STYLE_TYPE.PARAGRAPH)
    master_note.base_style = master.styles["Normal"]
    result = _render(tmp_path, sub, master)

    paragraph = _paragraph_with(result, "靠正文继承")
    assert paragraph.style.name.startswith("说明")
    assert paragraph.style.paragraph_format.alignment == WD_ALIGN_PARAGRAPH.CENTER
    assert paragraph.style.paragraph_format.line_spacing == 1.0
    assert paragraph.style.font.size == Pt(9)


def _clear_default_line(doc: Document) -> None:
    """去掉文档默认行距，行高才只由页面行网格决定。"""
    defaults = doc.styles.element.find(qn("w:docDefaults"))
    spacing = defaults.find(qn("w:pPrDefault")).find(qn("w:pPr")).find(qn("w:spacing"))
    for attribute in (qn("w:line"), qn("w:lineRule")):
        if attribute in spacing.attrib:
            del spacing.attrib[attribute]


def test_master_doc_grid_does_not_stretch_subdoc_lines(tmp_path: Path) -> None:
    """主模板行网格更疏时，子文档段落仍用自己的行距，并且不再吸附主模板网格。"""
    sub = Document()
    _clear_default_line(sub)
    _set_line_pitch(sub, "312")
    bare = sub.add_paragraph("按子文档行网格")
    _drop_paragraph_style(bare)

    master = Document()
    _set_normal(master, WD_ALIGN_PARAGRAPH.LEFT, 1.5, Pt(16))
    _set_line_pitch(master, "800")
    result = _render(tmp_path, sub, master)

    paragraph = _paragraph_with(result, "按子文档行网格")
    p_pr = paragraph._p.xpath("./w:pPr")[0]
    assert p_pr.xpath("./w:snapToGrid/@w:val") == ["0"]
    assert p_pr.xpath("./w:spacing/@w:line") == ["312"]
    assert p_pr.xpath("./w:spacing/@w:lineRule") == ["atLeast"]


def test_shared_numbering_instance_stays_continuous(tmp_path: Path) -> None:
    """同一套编号继续连编；另一套「重新开始于 1」仍然分开。"""
    sub = Document()
    _add_restarting_lists(sub)
    first = sub.add_paragraph("第一条")
    _bind_list(first, 1)
    second = sub.add_paragraph("第二条")
    _bind_list(second, 1)
    other = sub.add_paragraph("另一套")
    _bind_list(other, 2)

    result = _render(tmp_path, sub, Document())
    merged_first = _paragraph_with(result, "第一条")
    merged_second = _paragraph_with(result, "第二条")
    merged_other = _paragraph_with(result, "另一套")
    assert _num_id(merged_first) == _num_id(merged_second)
    assert _num_id(merged_first) != _num_id(merged_other)
