"""对比 fx-docxtpl（Python）与 docxtplrs（Rust）在 styleId 撞车场景下的子文档合并结果。

场景：子文档 Normal styleId=a；主模板 a=「正文图标题」(居中)、Normal=a0。
期望：合并后标题仍加粗，且 basedOn 不指向居中的「正文图标题」。

构建 docxtplrs（一次性）::

    uv pip install "maturin>=1.14.1" --python .venv/Scripts/python.exe
    git clone --depth 1 https://github.com/yiyinzhang/docxtplrs.git vendor/docxtplrs
    cd vendor/docxtplrs
    ..\\..\\.venv\\Scripts\\maturin.exe develop --release

运行::

    .venv\\Scripts\\python.exe scripts\\compare_docxtplrs_subdoc.py
"""

from __future__ import annotations

import re
import sys
import tempfile
import zipfile
from pathlib import Path

from docx import Document
from docx.enum.text import WD_ALIGN_PARAGRAPH
from lxml import etree

NS = {"w": "http://schemas.openxmlformats.org/wordprocessingml/2006/main"}
W_STYLE_ID = "{http://schemas.openxmlformats.org/wordprocessingml/2006/main}styleId"
W_VAL = "{http://schemas.openxmlformats.org/wordprocessingml/2006/main}val"


def _rewrite_zip_styles(
    path: Path,
    *,
    rewrite_normal_to: str | None = None,
    caption_id: str | None = None,
    heading_based_on: str | None = None,
    placeholder_to: str | None = None,
) -> None:
    with zipfile.ZipFile(path, "r") as zin:
        styles = etree.fromstring(zin.read("word/styles.xml"))
        document_xml = zin.read("word/document.xml").decode("utf-8")
        others = {
            name: zin.read(name)
            for name in zin.namelist()
            if name not in {"word/styles.xml", "word/document.xml"}
        }

    for el in styles.xpath("//w:style", namespaces=NS):
        name = (el.xpath("./w:name/@w:val", namespaces=NS) or [""])[0]
        if rewrite_normal_to and name == "Normal":
            el.set(W_STYLE_ID, rewrite_normal_to)
        if caption_id and name == "正文图标题":
            el.set(W_STYLE_ID, caption_id)
        for ref in el.xpath("./w:basedOn|./w:next|./w:link", namespaces=NS):
            val = ref.get(W_VAL)
            if rewrite_normal_to and val == "Normal":
                ref.set(W_VAL, rewrite_normal_to)
            if rewrite_normal_to == "a0" and val == "Normal":
                ref.set(W_VAL, "a0")
        if heading_based_on and name == "heading 4":
            for ref in el.xpath("./w:basedOn|./w:next", namespaces=NS):
                ref.set(W_VAL, heading_based_on)

    if placeholder_to is not None:
        document_xml = re.sub(
            r"<w:p[^>]*>.*?\{\{PLACEHOLDER\}\}.*?</w:p>",
            placeholder_to,
            document_xml,
            count=1,
            flags=re.S,
        )

    with zipfile.ZipFile(path, "w") as zout:
        for name, data in others.items():
            zout.writestr(name, data)
        zout.writestr(
            "word/styles.xml",
            etree.tostring(styles, xml_declaration=True, encoding="UTF-8"),
        )
        zout.writestr("word/document.xml", document_xml.encode("utf-8"))


def build_fixtures(td: Path) -> tuple[Path, Path]:
    sub_path = td / "sub.docx"
    sub = Document()
    sub.styles["Heading 4"].font.bold = True
    heading = sub.add_heading("PP*********规划方法、装置、设备及介质", level=4)
    for run in heading.runs:
        run.bold = None
    sub.add_paragraph("说明文字")
    sub.save(sub_path)
    _rewrite_zip_styles(sub_path, rewrite_normal_to="a", heading_based_on="a")

    master_path = td / "master.docx"
    master = Document()
    master.styles["Heading 4"].font.bold = False
    master.styles["Heading 4"].paragraph_format.alignment = WD_ALIGN_PARAGRAPH.LEFT
    caption = master.styles.add_style("正文图标题", 1)
    caption.paragraph_format.alignment = WD_ALIGN_PARAGRAPH.CENTER
    master.add_paragraph("BEFORE")
    master.add_paragraph("{{PLACEHOLDER}}")
    master.add_paragraph("AFTER")
    master.save(master_path)
    return sub_path, master_path


def analyze(label: str, path: Path) -> dict:
    with zipfile.ZipFile(path) as zf:
        styles = etree.fromstring(zf.read("word/styles.xml"))
        document = etree.fromstring(zf.read("word/document.xml"))

    result: dict = {"label": label, "path": str(path)}
    for p in document.xpath("//w:p", namespaces=NS):
        text = "".join(p.xpath(".//w:t/text()", namespaces=NS))
        if "规划方法" not in text:
            continue
        p_style = p.xpath("./w:pPr/w:pStyle/@w:val", namespaces=NS)
        result["text"] = text
        result["pStyle"] = p_style[0] if p_style else None
        if not p_style:
            break
        el = styles.xpath(f'//w:style[@w:styleId="{p_style[0]}"]', namespaces=NS)
        if not el:
            result["style_missing"] = True
            break
        based = el[0].xpath("./w:basedOn/@w:val", namespaces=NS)
        bold = bool(el[0].xpath("./w:rPr/w:b", namespaces=NS))
        result["basedOn"] = based[0] if based else None
        result["bold"] = bold
        if based:
            bel = styles.xpath(f'//w:style[@w:styleId="{based[0]}"]', namespaces=NS)
            if bel:
                result["based_name"] = (
                    bel[0].xpath("./w:name/@w:val", namespaces=NS) or [""]
                )[0]
                result["based_jc"] = bel[0].xpath("./w:pPr/w:jc/@w:val", namespaces=NS)
            else:
                result["based_name"] = None
                result["based_missing"] = True
        break

    a_el = styles.xpath('//w:style[@w:styleId="a"]', namespaces=NS)
    if a_el:
        result["id_a_name"] = (a_el[0].xpath("./w:name/@w:val", namespaces=NS) or [""])[
            0
        ]
        result["id_a_jc"] = a_el[0].xpath("./w:pPr/w:jc/@w:val", namespaces=NS)
    return result


def render_python(sub_path: Path, master_src: Path, out: Path) -> None:
    import docxtpl
    from docxtpl import DocxTemplate

    master = out.parent / "master_py.docx"
    master.write_bytes(master_src.read_bytes())
    _rewrite_zip_styles(
        master,
        rewrite_normal_to="a0",
        caption_id="a",
        placeholder_to="{{x}}",
    )
    tpl = DocxTemplate(str(master))
    tpl.render({"x": tpl.new_subdoc(str(sub_path))})
    tpl.save(str(out))
    print(f"python docxtpl={docxtpl.__version__}")


def render_rust(sub_path: Path, master_src: Path, out: Path) -> None:
    from docxtplrs import DocxTemplate

    master = out.parent / "master_rs.docx"
    master.write_bytes(master_src.read_bytes())
    # 保留段落结构，在 w:t 内放 {{p x }}（与 docxtplrs README 一致）
    with zipfile.ZipFile(master, "r") as zin:
        styles = zin.read("word/styles.xml")
        document_xml = zin.read("word/document.xml").decode("utf-8")
        others = {
            name: zin.read(name)
            for name in zin.namelist()
            if name not in {"word/styles.xml", "word/document.xml"}
        }
    styles_el = etree.fromstring(styles)
    for el in styles_el.xpath("//w:style", namespaces=NS):
        name = (el.xpath("./w:name/@w:val", namespaces=NS) or [""])[0]
        if name == "Normal":
            el.set(W_STYLE_ID, "a0")
        if name == "正文图标题":
            el.set(W_STYLE_ID, "a")
        for ref in el.xpath("./w:basedOn|./w:next|./w:link", namespaces=NS):
            if ref.get(W_VAL) == "Normal":
                ref.set(W_VAL, "a0")
    document_xml = document_xml.replace("{{PLACEHOLDER}}", "{{p x }}")
    with zipfile.ZipFile(master, "w") as zout:
        for name, data in others.items():
            zout.writestr(name, data)
        zout.writestr(
            "word/styles.xml",
            etree.tostring(styles_el, xml_declaration=True, encoding="UTF-8"),
        )
        zout.writestr("word/document.xml", document_xml.encode("utf-8"))

    tpl = DocxTemplate(str(master))
    tpl.render({"x": tpl.new_subdoc(str(sub_path))})
    tpl.save(str(out))
    print("rust docxtplrs ok")


def verdict(info: dict) -> str:
    if info.get("based_missing"):
        return "FAIL basedOn missing"
    based_jc = info.get("based_jc") or []
    if "center" in based_jc and info.get("based_name") == "正文图标题":
        return "FAIL inherits 正文图标题(center)"
    if not info.get("bold"):
        return "FAIL bold lost"
    if info.get("based_name") in {"Normal", "正文图标题"} and "center" in based_jc:
        return "FAIL basedOn center"
    return "OK"


def main() -> int:
    td = Path(tempfile.mkdtemp(prefix="fx_cmp_rs_"))
    print("td", td)
    sub_path, master_src = build_fixtures(td)

    py_out = td / "out_python.docx"
    rs_out = td / "out_rust.docx"
    render_python(sub_path, master_src, py_out)
    try:
        render_rust(sub_path, master_src, rs_out)
    except Exception as exc:  # noqa: BLE001
        print("rust render failed:", type(exc).__name__, exc)
        return 1

    py_info = analyze("python", py_out)
    rs_info = analyze("rust", rs_out)
    for info in (py_info, rs_info):
        print("---", info["label"], verdict(info))
        for key in (
            "pStyle",
            "bold",
            "basedOn",
            "based_name",
            "based_jc",
            "id_a_name",
            "id_a_jc",
        ):
            print(f"  {key}={info.get(key)!r}")

    py_ok = verdict(py_info) == "OK"
    rs_ok = verdict(rs_info) == "OK"
    if py_ok and rs_ok:
        print("RESULT: both OK on collision case")
        return 0
    print(f"RESULT: python={'OK' if py_ok else 'FAIL'} rust={'OK' if rs_ok else 'FAIL'}")
    return 0 if rs_ok else 2


if __name__ == "__main__":
    sys.exit(main())
