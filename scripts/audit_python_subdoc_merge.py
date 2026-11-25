"""用现有真实样本审计 Python（fx-docxtpl）子文档合并：样式遗漏 / 对齐错误 / 丢图。

检查项（相对子文档原文）：
1. 标题类段落：加粗不丢、有效对齐不变成 center（除非原文就是 center）
2. basedOn/next 不指向主模板「正文图标题」等居中图题样式（styleId 撞车）
3. 子文档中带 drawing/pict/object 的段落，合并后同类内容仍在
4. 抽样正文段落文字仍存在

用法::

    .venv\\Scripts\\python.exe scripts\\audit_python_subdoc_merge.py
    .venv\\Scripts\\python.exe scripts\\audit_python_subdoc_merge.py --workspace 310163cf-20ee-47f3-abb2-4cee40308fb9
"""

from __future__ import annotations

import argparse
import hashlib
import re
import shutil
import sqlite3
import stat
import sys
import tempfile
import zipfile
from dataclasses import dataclass, field
from pathlib import Path

from docxtpl import DocxTemplate
from lxml import etree

NS = {"w": "http://schemas.openxmlformats.org/wordprocessingml/2006/main"}
W = "{http://schemas.openxmlformats.org/wordprocessingml/2006/main}"
WORKSPACES = Path(r"f:\ai20260401\fx\.fx\workspaces")
DEFAULT_SUB = Path(
    r"e:\SoftWare\xwechat_files\wxid_kpge8ei2vwm122_4e9b\msg\file\2026-11\平台搭设施工方案.docx"
)
# 西星主模板（含 styleId=a → 正文图标题 居中）
DEFAULT_MASTER_BLOB = "data/blobs/72d7b54a-a131-4943-8979-52362dcc2d3b"
DEFAULT_WS = "310163cf-20ee-47f3-abb2-4cee40308fb9"


@dataclass
class Finding:
    severity: str  # error / warn / info
    code: str
    message: str


@dataclass
class AuditReport:
    label: str
    findings: list[Finding] = field(default_factory=list)
    stats: dict[str, int] = field(default_factory=dict)

    def add(self, severity: str, code: str, message: str) -> None:
        self.findings.append(Finding(severity, code, message))

    @property
    def errors(self) -> list[Finding]:
        return [f for f in self.findings if f.severity == "error"]

    @property
    def warns(self) -> list[Finding]:
        return [f for f in self.findings if f.severity == "warn"]


def _style_index(styles_xml: etree._Element) -> dict[str, dict]:
    out: dict[str, dict] = {}
    for el in styles_xml.xpath("//w:style", namespaces=NS):
        sid = el.get(f"{W}styleId")
        if not sid:
            continue
        out[sid] = {
            "name": (el.xpath("./w:name/@w:val", namespaces=NS) or [""])[0],
            "basedOn": (el.xpath("./w:basedOn/@w:val", namespaces=NS) or [None])[0],
            "next": (el.xpath("./w:next/@w:val", namespaces=NS) or [None])[0],
            "jc": (el.xpath("./w:pPr/w:jc/@w:val", namespaces=NS) or [None])[0],
            "bold": bool(el.xpath("./w:rPr/w:b[not(@w:val='0') and not(@w:val='false')]", namespaces=NS)),
            "el": el,
        }
    return out


def _effective_jc(styles: dict[str, dict], sid: str | None, direct_jc: str | None) -> str | None:
    if direct_jc:
        return direct_jc
    seen: set[str] = set()
    while sid and sid not in seen:
        seen.add(sid)
        info = styles.get(sid)
        if not info:
            return f"MISSING:{sid}"
        if info["jc"]:
            return info["jc"]
        sid = info["basedOn"]
    return None  # Word 默认 left/both 视主题而定；此处表示样式链无显式 jc


def _para_text(p_el: etree._Element) -> str:
    return "".join(p_el.xpath(".//w:t/text()", namespaces=NS))


def _has_visual(p_el: etree._Element) -> bool:
    for local in ("drawing", "pict", "object", "txbxContent"):
        if p_el.xpath(f".//*[local-name()='{local}']"):
            return True
    return False


def _outline_level(p_el: etree._Element, styles: dict[str, dict]) -> int | None:
    vals = p_el.xpath("./w:pPr/w:outlineLvl/@w:val", namespaces=NS)
    if vals:
        return int(vals[0])
    p_style = p_el.xpath("./w:pPr/w:pStyle/@w:val", namespaces=NS)
    if not p_style:
        return None
    info = styles.get(p_style[0])
    if not info:
        return None
    name = (info["name"] or "").lower()
    m = re.match(r"heading\s+(\d+)", name)
    if m:
        return int(m.group(1)) - 1
    # 样式自身 outlineLvl
    ol = info["el"].xpath("./w:pPr/w:outlineLvl/@w:val", namespaces=NS)
    if ol:
        return int(ol[0])
    return None


def _parse_xml(data: bytes) -> etree._Element:
    """子文档插入后 document.xml 可能带未在根声明的前缀；recover 以便审计。"""
    parser = etree.XMLParser(recover=True, huge_tree=True)
    return etree.fromstring(data, parser=parser)


def _load_doc_parts(path: Path) -> tuple[etree._Element, dict[str, dict], set[str]]:
    with zipfile.ZipFile(path) as zf:
        doc = _parse_xml(zf.read("word/document.xml"))
        styles = _style_index(_parse_xml(zf.read("word/styles.xml")))
        media = {n for n in zf.namelist() if n.startswith("word/media/")}
    return doc, styles, media


def build_master_with_real_styles(master_src: Path, slot_var: str, dest: Path) -> None:
    """从真实主模板抽出 styles 等部件，换上极简 body，避免渲染 40MB+ 全文。"""
    # 从真实 document 根节点抄命名空间，避免子文档 DrawingML 前缀缺失。
    with zipfile.ZipFile(master_src) as zin:
        root = _parse_xml(zin.read("word/document.xml"))
    nsmap = {k if k is not None else "w": v for k, v in root.nsmap.items()}
    # lxml 不允许 None 前缀写回时丢默认 ns；强制常用前缀齐全
    nsmap.setdefault("w", "http://schemas.openxmlformats.org/wordprocessingml/2006/main")
    nsmap.setdefault("r", "http://schemas.openxmlformats.org/officeDocument/2006/relationships")
    nsmap.setdefault(
        "wp", "http://schemas.openxmlformats.org/drawingml/2006/wordprocessingDrawing"
    )
    nsmap.setdefault("wp14", "http://schemas.microsoft.com/office/word/2010/wordprocessingDrawing")
    nsmap.setdefault("a", "http://schemas.openxmlformats.org/drawingml/2006/main")
    nsmap.setdefault("pic", "http://schemas.openxmlformats.org/drawingml/2006/picture")
    nsmap.setdefault("w14", "http://schemas.microsoft.com/office/word/2010/wordml")
    nsmap.setdefault("mc", "http://schemas.openxmlformats.org/markup-compatibility/2006")
    nsmap.setdefault("v", "urn:schemas-microsoft-com:vml")
    nsmap.setdefault("o", "urn:schemas-microsoft-com:office:office")

    doc_el = etree.Element("{%s}document" % nsmap["w"], nsmap=nsmap)
    body_el = etree.SubElement(doc_el, "{%s}body" % nsmap["w"])
    # Jinja 槽位作为 body 文本节点（与 fx-docxtpl 测试一致）
    body_el.text = "{{%s}}" % slot_var
    etree.SubElement(body_el, "{%s}sectPr" % nsmap["w"])
    body_xml = etree.tostring(
        doc_el, xml_declaration=True, encoding="UTF-8", standalone=True
    )

    with zipfile.ZipFile(master_src) as zin, zipfile.ZipFile(dest, "w") as zout:
        written_rels = False
        for name in zin.namelist():
            if name.startswith("word/media/"):
                continue
            if name == "word/document.xml":
                zout.writestr(name, body_xml)
                continue
            if name == "word/_rels/document.xml.rels":
                rels = zin.read(name).decode("utf-8", errors="ignore")
                rels = re.sub(
                    r'<Relationship[^>]*Target="media/[^"]*"[^>]*/>',
                    "",
                    rels,
                )
                zout.writestr(name, rels.encode("utf-8"))
                written_rels = True
                continue
            zout.writestr(name, zin.read(name))
        if not written_rels and "word/_rels/document.xml.rels" in zin.namelist():
            pass


def merge_python(master: Path, sub: Path, out: Path, slot_var: str) -> None:
    tpl = DocxTemplate(str(master))
    tpl.render({slot_var: tpl.new_subdoc(str(sub))})
    tpl.save(str(out))


def audit_merge(sub_path: Path, out_path: Path, master_styles: dict[str, dict], label: str) -> AuditReport:
    report = AuditReport(label=label)
    sub_doc, sub_styles, sub_media = _load_doc_parts(sub_path)
    out_doc, out_styles, out_media = _load_doc_parts(out_path)

    report.stats["sub_media"] = len(sub_media)
    report.stats["out_media"] = len(out_media)
    report.stats["sub_paras"] = len(sub_doc.xpath("//w:p", namespaces=NS))
    report.stats["out_paras"] = len(out_doc.xpath("//w:p", namespaces=NS))

    # 主模板里哪些 styleId 是「居中图题」类（按名称启发式）
    center_caption_ids = {
        sid
        for sid, info in master_styles.items()
        if info["jc"] == "center"
        and any(k in (info["name"] or "") for k in ("图标题", "图题", "表标题", "题注"))
    }
    if not center_caption_ids:
        # 西星已知 a=正文图标题
        for sid, info in master_styles.items():
            if info["name"] == "正文图标题" and info["jc"] == "center":
                center_caption_ids.add(sid)

    # 子文档标题抽样：outline 或 heading 名
    heading_samples: list[tuple[str, str | None, str | None, bool, bool]] = []
    visual_texts: list[str] = []
    body_samples: list[str] = []

    for p in sub_doc.xpath("//w:p", namespaces=NS):
        text = _para_text(p).strip()
        if _has_visual(p):
            visual_texts.append(text[:80])
        p_style = (p.xpath("./w:pPr/w:pStyle/@w:val", namespaces=NS) or [None])[0]
        direct_jc = (p.xpath("./w:pPr/w:jc/@w:val", namespaces=NS) or [None])[0]
        ol = _outline_level(p, sub_styles)
        is_heading = ol is not None or (
            p_style is not None
            and "heading" in ((sub_styles.get(p_style) or {}).get("name") or "").lower()
        )
        if is_heading and text:
            eff = _effective_jc(sub_styles, p_style, direct_jc)
            bold = False
            if p_style and p_style in sub_styles:
                bold = sub_styles[p_style]["bold"]
            # run 级加粗也算
            if p.xpath(".//w:rPr/w:b[not(@w:val='0') and not(@w:val='false')]", namespaces=NS):
                bold = True
            heading_samples.append((text[:120], p_style, eff, bold, _has_visual(p)))
        elif text and len(body_samples) < 30:
            body_samples.append(text[:100])

    report.stats["sub_headings"] = len(heading_samples)
    report.stats["sub_visual_paras"] = len(visual_texts)

    # 在输出中按文本定位标题
    out_by_text: dict[str, etree._Element] = {}
    for p in out_doc.xpath("//w:p", namespaces=NS):
        text = _para_text(p).strip()
        if text and text not in out_by_text:
            out_by_text[text] = p

    bold_ok = bold_fail = align_fail = based_fail = missing_heading = 0
    for text, _sid, sub_jc, sub_bold, _vis in heading_samples:
        # 编号域可能导致输出文本无「2.2.1」前缀；用后缀匹配
        matched = out_by_text.get(text)
        if matched is None:
            for ot, op in out_by_text.items():
                if text in ot or ot in text:
                    matched = op
                    break
        if matched is None:
            missing_heading += 1
            report.add("error", "heading_missing", f"标题在输出中未找到: {text!r}")
            continue

        op_style = (matched.xpath("./w:pPr/w:pStyle/@w:val", namespaces=NS) or [None])[0]
        op_direct = (matched.xpath("./w:pPr/w:jc/@w:val", namespaces=NS) or [None])[0]
        out_jc = _effective_jc(out_styles, op_style, op_direct)

        # basedOn 撞车：输出样式 basedOn/next 指向居中图题 id
        if op_style and op_style in out_styles:
            info = out_styles[op_style]
            for ref_name, ref_id in (("basedOn", info["basedOn"]), ("next", info["next"])):
                if ref_id and ref_id in center_caption_ids:
                    based_fail += 1
                    report.add(
                        "error",
                        "style_id_collision",
                        f"标题 {text!r} 的样式 {op_style!r}.{ref_name}={ref_id!r} "
                        f"指向居中图题「{(master_styles.get(ref_id) or out_styles.get(ref_id) or {}).get('name')}」",
                    )
            out_bold = info["bold"]
            if matched.xpath(".//w:rPr/w:b[not(@w:val='0') and not(@w:val='false')]", namespaces=NS):
                out_bold = True
            if sub_bold and not out_bold:
                # 样式链继承加粗也算：走 basedOn
                cur = info["basedOn"]
                seen: set[str] = set()
                while cur and cur not in seen and not out_bold:
                    seen.add(cur)
                    bi = out_styles.get(cur)
                    if not bi:
                        break
                    out_bold = bi["bold"]
                    cur = bi["basedOn"]
            if sub_bold and not out_bold:
                bold_fail += 1
                report.add("error", "bold_lost", f"标题加粗丢失: {text!r} style={op_style!r}")
            else:
                bold_ok += 1

        # 对齐：原文非 center，输出有效 jc 却是 center → 回归
        if sub_jc != "center" and out_jc == "center":
            align_fail += 1
            report.add(
                "error",
                "align_became_center",
                f"标题对齐由 {sub_jc!r} 变成 center: {text!r} out_style={op_style!r}",
            )
        elif sub_jc == "center" and out_jc and out_jc != "center":
            report.add(
                "warn",
                "align_center_lost",
                f"原文居中标题合并后 jc={out_jc!r}: {text!r}",
            )

    # 图片/OLE：按内容哈希比对。孤儿 media（正文未引用）未带入记 info。
    def _media_sha1(path: Path) -> dict[str, str]:
        digests: dict[str, str] = {}
        with zipfile.ZipFile(path) as zf:
            for name in zf.namelist():
                if name.startswith("word/media/"):
                    digests[name] = hashlib.sha1(zf.read(name)).hexdigest()
        return digests

    sub_media_map = _media_sha1(sub_path)
    out_hashes = set(_media_sha1(out_path).values())
    sub_hashes = set(sub_media_map.values())
    report.stats["sub_media_unique"] = len(sub_hashes)
    report.stats["out_media_unique"] = len(out_hashes)
    missing_hashes = sub_hashes - out_hashes
    if missing_hashes:
        with zipfile.ZipFile(sub_path) as zf:
            rels = zf.read("word/_rels/document.xml.rels")
            doc_xml = zf.read("word/document.xml")
        used_rids = {
            x.decode()
            for x in re.findall(rb'r:(?:embed|id|link)="(rId\d+)"', doc_xml)
        }
        rel_root = etree.fromstring(rels)
        rid_to_target = {
            rel.get("Id"): rel.get("Target")
            for rel in rel_root
            if rel.get("Id") and rel.get("Target")
        }
        referenced_basenames: set[str] = set()
        for rid in used_rids:
            tgt = (rid_to_target.get(rid) or "").replace("\\", "/")
            if "media/" in tgt:
                referenced_basenames.add(Path(tgt).name)
        missing_referenced: list[str] = []
        missing_orphan: list[str] = []
        for name, digest in sub_media_map.items():
            if digest not in missing_hashes:
                continue
            if Path(name).name in referenced_basenames:
                missing_referenced.append(name)
            else:
                missing_orphan.append(name)
        if missing_referenced:
            report.add(
                "error",
                "media_content_missing",
                f"被引用的媒体内容丢失: {missing_referenced}",
            )
        if missing_orphan:
            report.add(
                "info",
                "media_orphan_dropped",
                f"未引用的孤儿 media 未带入（可接受）: {missing_orphan}",
            )
    elif sub_media and not out_media:
        report.add("error", "media_missing_all", "子文档有 media，输出没有任何 media")


    # 正文抽样是否还在
    missing_body = 0
    out_all_text = "\n".join(out_by_text.keys())
    for sample in body_samples[:15]:
        if sample not in out_all_text and not any(sample[:40] in t for t in out_by_text):
            missing_body += 1
            report.add("warn", "body_text_missing", f"正文抽样未找到: {sample!r}")

    report.stats.update(
        {
            "bold_ok": bold_ok,
            "bold_fail": bold_fail,
            "align_fail": align_fail,
            "based_fail": based_fail,
            "missing_heading": missing_heading,
            "missing_body": missing_body,
            "center_caption_ids": len(center_caption_ids),
        }
    )
    return report


def find_extra_subdocs(workspace: Path, limit: int = 5) -> list[Path]:
    """从 catalog 优先挑施工方案类 .docx，再补其它中等体积样本。"""
    db = workspace / "catalog.db"
    if not db.exists():
        return []
    con = sqlite3.connect(db)
    rows = con.execute(
        "SELECT name, storage_key, size_bytes FROM vfs_node "
        "WHERE lower(name) LIKE '%.docx' AND size_bytes BETWEEN 50000 AND 5000000 "
        "ORDER BY size_bytes DESC"
    ).fetchall()
    con.close()
    preferred: list[Path] = []
    others: list[Path] = []
    for name, key, _size in rows:
        if not key or name.startswith("~$"):
            continue
        if any(x in name for x in ("技术文件", "模版", "模板", "证.docx", "身份证", "养老保险")):
            continue
        path = workspace / key
        if not path.exists():
            continue
        if any(k in name for k in ("方案", "工艺", "机具", "材料", "薄弱", "进度")):
            preferred.append(path)
        else:
            others.append(path)
    out: list[Path] = []
    for path in preferred + others:
        if path not in out:
            out.append(path)
        if len(out) >= limit:
            break
    return out


def print_report(report: AuditReport) -> None:
    print("=" * 72)
    print(report.label)
    print("stats:", report.stats)
    if not report.findings:
        print("findings: (none)")
        return
    for f in report.findings:
        print(f"  [{f.severity}] {f.code}: {f.message}")


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--workspace", default=DEFAULT_WS)
    parser.add_argument("--sub", type=Path, default=DEFAULT_SUB)
    parser.add_argument("--extra", action="store_true", help="额外抽查工作区内其它小 docx")
    args = parser.parse_args()

    ws = WORKSPACES / args.workspace
    master_src = ws / DEFAULT_MASTER_BLOB
    if not master_src.exists():
        # 其它工作区可能有同一 blob
        candidates = list(WORKSPACES.glob(f"*/{DEFAULT_MASTER_BLOB}"))
        if not candidates:
            print("找不到西星主模板 blob:", master_src)
            return 2
        master_src = candidates[0]
        ws = master_src.parents[2]

    if not args.sub.exists():
        print("找不到子文档:", args.sub)
        return 2

    import docxtpl

    print("docxtpl", docxtpl.__version__, docxtpl.__file__)
    print("workspace", ws)
    print("master", master_src, master_src.stat().st_size)
    print("sub", args.sub, args.sub.stat().st_size)

    td = Path(tempfile.mkdtemp(prefix="fx_audit_py_"))
    print("td", td)

    # 读取主模板样式索引（用于识别居中图题 id）
    with zipfile.ZipFile(master_src) as zf:
        master_styles = _style_index(etree.fromstring(zf.read("word/styles.xml")))
    print(
        "master styleId=a:",
        {k: master_styles[k] for k in master_styles if k == "a"},
    )

    slot = "平台搭设施工方案"
    slim_master = td / "master_slim.docx"
    build_master_with_real_styles(master_src, slot, slim_master)

    sub_copy = td / "sub.docx"
    shutil.copy2(args.sub, sub_copy)
    sub_copy.chmod(sub_copy.stat().st_mode | stat.S_IWRITE)

    out = td / "out.docx"
    try:
        merge_python(slim_master, sub_copy, out, slot)
    except Exception as exc:  # noqa: BLE001
        print("MERGE FAILED:", type(exc).__name__, exc)
        return 1

    report = audit_merge(sub_copy, out, master_styles, f"primary:{args.sub.name}")
    print_report(report)

    exit_code = 0 if not report.errors else 1

    if args.extra:
        for path in find_extra_subdocs(ws):
            sub2 = td / f"extra_{path.name}"
            shutil.copy2(path, sub2)
            sub2.chmod(sub2.stat().st_mode | stat.S_IWRITE)
            slim2 = td / f"master_for_{path.stem}.docx"
            build_master_with_real_styles(master_src, "x", slim2)
            out2 = td / f"out_{path.stem}.docx"
            try:
                merge_python(slim2, sub2, out2, "x")
            except Exception as exc:  # noqa: BLE001
                print(f"EXTRA MERGE FAIL {path.name}: {type(exc).__name__}: {exc}")
                exit_code = 1
                continue
            r2 = audit_merge(sub2, out2, master_styles, f"extra:{path.name}")
            print_report(r2)
            if r2.errors:
                exit_code = 1

    # 单元级回归一并提示
    print("=" * 72)
    print("hint: also run pytest tests/test_docxtpl_preserve_styles.py -q")
    return exit_code


if __name__ == "__main__":
    sys.exit(main())
