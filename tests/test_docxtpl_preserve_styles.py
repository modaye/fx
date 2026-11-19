"""本地 docxtpl fork：子文档 Heading 样式加粗在合并后必须保留。"""

from __future__ import annotations

import re
import zipfile
from pathlib import Path

import docxtpl
from docx import Document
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
