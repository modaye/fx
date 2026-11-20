"""可选：docxtplrs（Rust）子文档合并在 styleId 撞车时不得继承「正文图标题」居中。

未安装 docxtplrs 时跳过。构建方式见 ``scripts/compare_docxtplrs_subdoc.py`` 顶部说明。
"""

from __future__ import annotations

import zipfile
from pathlib import Path

import pytest
from docx import Document
from docx.enum.text import WD_ALIGN_PARAGRAPH
from lxml import etree

pytest.importorskip("docxtplrs")

from docxtplrs import DocxTemplate  # noqa: E402

NS = {"w": "http://schemas.openxmlformats.org/wordprocessingml/2006/main"}
W_STYLE_ID = "{http://schemas.openxmlformats.org/wordprocessingml/2006/main}styleId"
W_VAL = "{http://schemas.openxmlformats.org/wordprocessingml/2006/main}val"


def test_docxtplrs_subdoc_avoids_caption_center_collision(tmp_path: Path) -> None:
    sub_path = tmp_path / "sub.docx"
    sub = Document()
    sub.styles["Heading 4"].font.bold = True
    heading = sub.add_heading("PP*********规划方法、装置、设备及介质", level=4)
    for run in heading.runs:
        run.bold = None
    sub.save(sub_path)

    with zipfile.ZipFile(sub_path, "r") as zin:
        styles = etree.fromstring(zin.read("word/styles.xml"))
        document = zin.read("word/document.xml")
        others = {
            name: zin.read(name)
            for name in zin.namelist()
            if name not in {"word/styles.xml", "word/document.xml"}
        }
    for el in styles.xpath("//w:style", namespaces=NS):
        name = (el.xpath("./w:name/@w:val", namespaces=NS) or [""])[0]
        if name == "Normal":
            el.set(W_STYLE_ID, "a")
        for ref in el.xpath("./w:basedOn|./w:next|./w:link", namespaces=NS):
            if ref.get(W_VAL) == "Normal":
                ref.set(W_VAL, "a")
        if name == "heading 4":
            for ref in el.xpath("./w:basedOn|./w:next", namespaces=NS):
                ref.set(W_VAL, "a")
    with zipfile.ZipFile(sub_path, "w") as zout:
        for name, data in others.items():
            zout.writestr(name, data)
        zout.writestr(
            "word/styles.xml",
            etree.tostring(styles, xml_declaration=True, encoding="UTF-8"),
        )
        zout.writestr("word/document.xml", document)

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
    for el in styles.xpath("//w:style", namespaces=NS):
        name = (el.xpath("./w:name/@w:val", namespaces=NS) or [""])[0]
        if name == "Normal":
            el.set(W_STYLE_ID, "a0")
        if name == "正文图标题":
            el.set(W_STYLE_ID, "a")
        for ref in el.xpath("./w:basedOn|./w:next|./w:link", namespaces=NS):
            if ref.get(W_VAL) == "Normal":
                ref.set(W_VAL, "a0")
    document_xml = document_xml.replace("{{PLACEHOLDER}}", "{{p x }}")
    with zipfile.ZipFile(master_path, "w") as zout:
        for name, data in others.items():
            zout.writestr(name, data)
        zout.writestr(
            "word/styles.xml",
            etree.tostring(styles, xml_declaration=True, encoding="UTF-8"),
        )
        zout.writestr("word/document.xml", document_xml.encode("utf-8"))

    tpl = DocxTemplate(str(master_path))
    tpl.render({"x": tpl.new_subdoc(str(sub_path))})
    out = tmp_path / "out.docx"
    tpl.save(str(out))

    with zipfile.ZipFile(out) as zf:
        styles = etree.fromstring(zf.read("word/styles.xml"))
        document = etree.fromstring(zf.read("word/document.xml"))

    heading_paras = [
        p
        for p in document.xpath("//w:p", namespaces=NS)
        if "规划方法" in "".join(p.xpath(".//w:t/text()", namespaces=NS))
    ]
    assert heading_paras
    p_style = heading_paras[0].xpath("./w:pPr/w:pStyle/@w:val", namespaces=NS)
    assert p_style
    style_el = styles.xpath(f'//w:style[@w:styleId="{p_style[0]}"]', namespaces=NS)
    assert style_el
    assert style_el[0].xpath("./w:rPr/w:b", namespaces=NS), "加粗应保留"
    based = style_el[0].xpath("./w:basedOn/@w:val", namespaces=NS)
    assert based
    based_el = styles.xpath(f'//w:style[@w:styleId="{based[0]}"]', namespaces=NS)
    assert based_el
    based_name = (based_el[0].xpath("./w:name/@w:val", namespaces=NS) or [""])[0]
    based_jc = based_el[0].xpath("./w:pPr/w:jc/@w:val", namespaces=NS)
    assert based_name == "Normal"
    assert "center" not in based_jc
    # Rust 路径会把冲突的子文档 Normal(a) 复制为 a_1，而不是误用主模板 a
    assert based[0] != "a" or based_name != "正文图标题"
