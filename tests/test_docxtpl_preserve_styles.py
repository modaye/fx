"""本地 docxtpl fork：子文档 Heading 样式加粗在合并后必须保留。"""

from __future__ import annotations

import re
import zipfile
from pathlib import Path

import docxtpl
from docx import Document
from docx.enum.text import WD_ALIGN_PARAGRAPH
from docxtpl import DocxTemplate


def _write_master_with_subdoc_slot(path: Path, var_name: str) -> None:
    doc = Document()
    doc.styles["Heading 4"].font.bold = False
    doc.add_paragraph("BEFORE")
    doc.add_paragraph("{{PLACEHOLDER}}")
    doc.add_paragraph("AFTER")
    doc.save(path)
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


def test_fork_version_is_local() -> None:
    assert "fx" in docxtpl.__version__


def test_subdoc_heading4_bold_preserved_by_default(tmp_path: Path) -> None:
    """主模板 Heading 4 不加粗；子文档靠样式加粗；默认 preserve_styles 后仍加粗。"""
    sub_path = tmp_path / "sub.docx"
    sub = Document()
    sub.styles["Heading 4"].font.bold = True
    heading = sub.add_heading("PP*********规划方法、装置、设备及介质", level=4)
    for run in heading.runs:
        run.bold = None
    sub.add_paragraph("说明文字")
    sub.save(sub_path)

    master_path = tmp_path / "master.docx"
    _write_master_with_subdoc_slot(master_path, "平台搭设施工方案")

    tpl = DocxTemplate(str(master_path))
    tpl.render({"平台搭设施工方案": tpl.new_subdoc(str(sub_path))})
    out = tmp_path / "out.docx"
    tpl.save(str(out))

    result = Document(str(out))
    assert result.styles["Heading 4"].font.bold in {None, False}
    matched = [p for p in result.paragraphs if "规划方法" in p.text]
    assert matched, "未找到合并后的标题"
    for paragraph in matched:
        style_bold = result.styles[paragraph.style.name].font.bold
        assert style_bold is True, f"样式 {paragraph.style.name!r} 未保留加粗"
        assert paragraph.style.name != "Heading 4"


def test_preserved_heading_based_on_remapped_away_from_center_collision(
    tmp_path: Path,
) -> None:
    """
    回归：子文档 Normal 的 styleId=a，主模板 a=「正文图标题」(居中)。

    preserve_styles 复制 Heading 后若不重写 basedOn/next，标题会继承居中。
    """
    from lxml import etree

    ns = {"w": "http://schemas.openxmlformats.org/wordprocessingml/2006/main"}
    w_style_id = "{http://schemas.openxmlformats.org/wordprocessingml/2006/main}styleId"
    w_val = "{http://schemas.openxmlformats.org/wordprocessingml/2006/main}val"

    sub_path = tmp_path / "sub.docx"
    sub = Document()
    sub.styles["Heading 4"].font.bold = True
    heading = sub.add_heading("PP*********规划方法、装置、设备及介质", level=4)
    for run in heading.runs:
        run.bold = None
    sub.add_paragraph("说明文字")
    sub.save(sub_path)

    def _rewrite_sub_normal_id_to_a(path: Path) -> None:
        with zipfile.ZipFile(path, "r") as zin:
            styles = etree.fromstring(zin.read("word/styles.xml"))
            document = etree.fromstring(zin.read("word/document.xml"))
            others = {
                name: zin.read(name)
                for name in zin.namelist()
                if name not in {"word/styles.xml", "word/document.xml"}
            }
        for el in styles.xpath("//w:style", namespaces=ns):
            name = (el.xpath("./w:name/@w:val", namespaces=ns) or [""])[0]
            if name == "Normal":
                el.set(w_style_id, "a")
            for ref in el.xpath("./w:basedOn|./w:next|./w:link", namespaces=ns):
                if ref.get(w_val) == "Normal":
                    ref.set(w_val, "a")
        for el in styles.xpath('//w:style[@w:styleId="Heading4"]', namespaces=ns):
            for ref in el.xpath("./w:basedOn|./w:next", namespaces=ns):
                ref.set(w_val, "a")
        with zipfile.ZipFile(path, "w") as zout:
            for name, data in others.items():
                zout.writestr(name, data)
            zout.writestr(
                "word/styles.xml",
                etree.tostring(styles, xml_declaration=True, encoding="UTF-8"),
            )
            zout.writestr(
                "word/document.xml",
                etree.tostring(document, xml_declaration=True, encoding="UTF-8"),
            )

    _rewrite_sub_normal_id_to_a(sub_path)

    master_path = tmp_path / "master.docx"
    master = Document()
    master.styles["Heading 4"].font.bold = False
    caption = master.styles.add_style("正文图标题", 1)
    caption.paragraph_format.alignment = WD_ALIGN_PARAGRAPH.CENTER
    master.add_paragraph("BEFORE")
    master.add_paragraph("{{PLACEHOLDER}}")
    master.add_paragraph("AFTER")
    master.save(master_path)

    with zipfile.ZipFile(master_path, "r") as zin:
        styles = etree.fromstring(zin.read("word/styles.xml"))
        document_xml = zin.read("word/document.xml").decode("utf-8")
        others = {
            name: zin.read(name)
            for name in zin.namelist()
            if name not in {"word/styles.xml", "word/document.xml"}
        }
    for el in styles.xpath("//w:style", namespaces=ns):
        name = (el.xpath("./w:name/@w:val", namespaces=ns) or [""])[0]
        if name == "Normal":
            el.set(w_style_id, "a0")
        if name == "正文图标题":
            el.set(w_style_id, "a")
        for ref in el.xpath("./w:basedOn|./w:next|./w:link", namespaces=ns):
            if ref.get(w_val) == "Normal":
                ref.set(w_val, "a0")
    document_xml = re.sub(
        r"<w:p[^>]*>.*?\{\{PLACEHOLDER\}\}.*?</w:p>",
        "{{平台搭设施工方案}}",
        document_xml,
        count=1,
        flags=re.S,
    )
    with zipfile.ZipFile(master_path, "w") as zout:
        for name, data in others.items():
            zout.writestr(name, data)
        zout.writestr(
            "word/styles.xml",
            etree.tostring(styles, xml_declaration=True, encoding="UTF-8"),
        )
        zout.writestr("word/document.xml", document_xml.encode("utf-8"))

    tpl = DocxTemplate(str(master_path))
    tpl.render({"平台搭设施工方案": tpl.new_subdoc(str(sub_path))})
    out = tmp_path / "out.docx"
    tpl.save(str(out))

    with zipfile.ZipFile(out) as zf:
        styles = etree.fromstring(zf.read("word/styles.xml"))
        document = etree.fromstring(zf.read("word/document.xml"))

    heading_paras = [
        p
        for p in document.xpath("//w:p", namespaces=ns)
        if "规划方法" in "".join(p.xpath(".//w:t/text()", namespaces=ns))
    ]
    assert heading_paras
    p_style = heading_paras[0].xpath("./w:pPr/w:pStyle/@w:val", namespaces=ns)
    assert p_style, "标题应挂有段落样式"
    style_el = styles.xpath(f'//w:style[@w:styleId="{p_style[0]}"]', namespaces=ns)
    assert style_el
    based = style_el[0].xpath("./w:basedOn/@w:val", namespaces=ns)
    assert based == ["a0"], f"basedOn 应指向主模板 Normal(a0)，实际 {based}"
    next_ids = style_el[0].xpath("./w:next/@w:val", namespaces=ns)
    if next_ids:
        assert next_ids == ["a0"], f"next 应指向 Normal(a0)，实际 {next_ids}"
    based_el = styles.xpath('//w:style[@w:styleId="a0"]', namespaces=ns)
    assert based_el
    assert (based_el[0].xpath("./w:name/@w:val", namespaces=ns) or [""])[0] == "Normal"
    caption_el = styles.xpath('//w:style[@w:styleId="a"]', namespaces=ns)
    assert caption_el
    assert (caption_el[0].xpath("./w:pPr/w:jc/@w:val", namespaces=ns) or [""])[
        0
    ] == "center"


def test_preserve_styles_can_be_disabled(tmp_path: Path) -> None:
    """显式关闭时仍走主模板样式（与上游行为一致）。"""
    from docxtpl.subdoc import Subdoc

    sub_path = tmp_path / "sub.docx"
    sub = Document()
    sub.styles["Heading 4"].font.bold = True
    heading = sub.add_heading("仅样式加粗的标题", level=4)
    for run in heading.runs:
        run.bold = None
    sub.save(sub_path)

    master_path = tmp_path / "master.docx"
    _write_master_with_subdoc_slot(master_path, "子文档")

    tpl = DocxTemplate(str(master_path))
    tpl.render({"子文档": Subdoc(tpl, str(sub_path), preserve_styles=False)})
    out = tmp_path / "out.docx"
    tpl.save(str(out))

    result = Document(str(out))
    matched = [p for p in result.paragraphs if "仅样式加粗" in p.text]
    assert matched
    assert matched[0].style.name == "Heading 4"
    assert result.styles["Heading 4"].font.bold in {None, False}
