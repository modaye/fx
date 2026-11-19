"""docxtpl 渲染之后的文档清洗：表格空白行、空标题、连续空段与空白页。

本模块全是无状态纯函数：输入一份内存中的 ``Document``（或已落盘的 .docx 路径），就地清理并
返回是否改动。批量渲染走 :func:`apply_postprocess`，在第一次保存前完成；
:func:`postprocess_document` 留给已经写盘的文件。

判空策略（避免误删流程图 / OLE / 域 / 分节符）：
**默认保留，白名单才删。** 只有段落 XML 全部是 Word 主命名空间下的「空白脚手架」
（段落/run 属性、空白 ``w:t`` 等）才视为可删空段。任何非 ``w:`` 内容、未知 run 内容、
图片/OLE/域/表格/分节符都视为有内容。黑名单补丁无法穷尽真实 Word 文档。
"""

from __future__ import annotations

import re
from pathlib import Path
from typing import Any

from docx import Document
from docx.oxml.ns import qn
from docx.text.paragraph import Paragraph
from loguru import logger

# OOXML WordprocessingML 主命名空间。其它命名空间（VML / DrawingML / Math / mc…）一律保留。
_WML_NS = "http://schemas.openxmlformats.org/wordprocessingml/2006/main"

# 可出现在「纯空白段」里的 w: 元素（内容层）。属性层（pPr/rPr 子树）另案处理。
_BLANK_SCAFFOLD_LOCALS = frozenset(
    {
        "pPr",
        "r",
        "rPr",
        "t",  # 仅空白文本；非空白在扫描时另行拒绝
        "bookmarkStart",
        "bookmarkEnd",
        "proofErr",
        "lastRenderedPageBreak",
        "cr",  # 软回车，可视作空白脚手架
        "tab",  # 仅 tab 的段仍算版面空白；若需保留可移出
    }
)

# 明确表示「有内容 / 有结构」的 w: 元素——即使没有可见文字也绝不能删。
_CONTENT_LOCALS = frozenset(
    {
        "drawing",
        "pict",
        "object",
        "tbl",
        "sectPr",
        "fldChar",
        "instrText",
        "fldSimple",
        "hyperlink",
        "subDoc",
        "commentReference",
        "footnoteReference",
        "endnoteReference",
        "del",
        "ins",
        "moveFrom",
        "moveTo",
        "sdt",
        "txbxContent",
        "ruby",
        "sym",
    }
)


def apply_postprocess(doc: Document, table_row_keywords: list[str]) -> bool:
    """
    在内存中的文档上清洗：表格空行、空标题、连续空段、空白页。

    连续空行压缩跳过第一页（封面，至第一个分页符为止）。返回值表示文档是否被改动。
    """
    changed = False
    if table_row_keywords:
        changed = remove_empty_table_rows(doc, table_row_keywords) or changed
    changed = remove_empty_headings(doc) or changed
    changed = collapse_extra_empty_paragraphs(doc, max_empty=0) or changed
    changed = remove_blank_pages(doc) or changed
    return changed


def postprocess_document(
    output_path: Path,
    table_row_keywords: list[str],
) -> None:
    """
    打开已生成的 Word 并清洗，有改动时写回。

    批量渲染走 :func:`apply_postprocess`，在第一次保存前完成同样的清洗。
    本函数留给已经落盘的文件。
    """
    doc = Document(str(output_path))
    if apply_postprocess(doc, table_row_keywords):
        doc.save(str(output_path))
        logger.debug("模板生成后清洗已写回: {}", output_path)


def remove_empty_table_rows(doc: Document, keywords: list[str]) -> bool:
    """
    删除「整行各单元格均为空白」的表格行。

    配置列中的关键字**不再**用于「含该子串则删整行」（否则会误删仍带说明/占位文字的指示行）。
    关键字仅用于**圈定要清理的表格**：若某表任一单元格曾出现任一关键字，则对该表删除全空行；
    若渲染后文档中已无任何关键字，则回退为对**所有**表格执行全空行删除（与开启该能力时的预期一致）。
    """
    if not keywords:
        return False
    kws = [k.strip() for k in keywords if k and str(k).strip()]
    if not kws:
        return False
    tables = list(doc.tables)
    if not tables:
        return False
    matched = [t for t in tables if _table_contains_any_keyword(t, kws)]
    targets = matched if matched else tables
    changed = False
    for table in targets:
        rows_to_remove: list[Any] = []
        for row in table.rows:
            if _table_row_is_all_cells_empty(row):
                rows_to_remove.append(row._tr)
        for row_element in rows_to_remove:
            row_element.getparent().remove(row_element)
            changed = True
    return changed


def remove_empty_headings(doc: Document) -> bool:
    """
    删除空标题 / 仅编号标题。

    对齐外部 ``remove_empty_headings.py`` 的判定；额外跳过目录样式与含 Word 域的段落，
    避免误删 TOC 域结构（否则会出现可见的 ``TOC \\o ...`` 且右键无「更新域」）。
    """
    changed = False
    paragraphs_to_remove = [
        paragraph for paragraph in doc.paragraphs if _should_remove_as_empty_heading(paragraph)
    ]
    for paragraph in paragraphs_to_remove:
        _remove_paragraph(paragraph)
        changed = True

    for table in doc.tables:
        for row in table.rows:
            for cell in row.cells:
                cell_paragraphs = list(cell.paragraphs)
                for paragraph in cell_paragraphs:
                    if not _should_remove_as_empty_heading(paragraph):
                        continue
                    _remove_paragraph(paragraph)
                    changed = True
    return changed


def collapse_extra_empty_paragraphs(doc: Document, max_empty: int = 0) -> bool:
    """
    压缩连续空白段落：每一段连续空行中**最多保留** ``max_empty`` 行空白行。

    生成后默认 ``max_empty=0``，出现一行空白就删。``max_empty=3`` 时若连续出现 5 个空段则保留前 3 个、删后 2 个。
    非空白内容会重置当前连续空行计数。

    第一页（封面）跳过：在遇到第一个分页符，或「下一页 / 奇数页 / 偶数页」分节符之前，
    空白行全部保留。封面常靠大量空行撑版面；正文从该分页之后才按 ``max_empty`` 压缩。
    文档中没有这类分页标记时，整篇仍按 ``max_empty`` 压缩。
    """
    body = doc.element.body
    elements = list(body)
    has_page_boundary = any(
        element.tag == qn("w:p")
        and (
            _paragraph_starts_new_page(Paragraph(element, doc))
            or paragraph_ends_page(Paragraph(element, doc))
        )
        for element in elements
    )
    kept_elements: list[Any] = []
    kept_empty_in_run = 0
    changed = False
    # 没有分页标记时不存在可跳过的封面页，整篇按 max_empty 压缩
    on_first_page = has_page_boundary

    for element in elements:
        if element.tag == qn("w:p"):
            paragraph = Paragraph(element, doc)
            if on_first_page and _paragraph_starts_new_page(paragraph):
                on_first_page = False
                kept_empty_in_run = 0
            elif on_first_page:
                kept_elements.append(element)
                if paragraph_ends_page(paragraph):
                    on_first_page = False
                    kept_empty_in_run = 0
                continue
            if _is_empty_paragraph(paragraph):
                if kept_empty_in_run < max_empty:
                    kept_elements.append(element)
                    kept_empty_in_run += 1
                else:
                    changed = True
                continue
            kept_empty_in_run = 0
            kept_elements.append(element)
            continue
        if on_first_page:
            kept_elements.append(element)
            continue
        kept_elements.append(element)
        kept_empty_in_run = 0

    if not changed:
        return False

    _replace_body_elements(body, kept_elements)
    return True


def remove_blank_pages(doc: Document) -> bool:
    """
    删除空白页：去掉文档开头或连续重复的「仅分页符」段落。

    保留第一个分页符（正常分页），删除紧随其后的多余分页符，避免连出空白页。
    """
    body = doc.element.body
    kept_elements: list[Any] = []
    changed = False
    prev_was_page_break_only = False

    for element in list(body):
        if element.tag == qn("w:p"):
            paragraph = Paragraph(element, doc)
            if is_page_break_only_paragraph(paragraph):
                # 文首分页符、或连续分页符 → 空白页
                if not kept_elements or prev_was_page_break_only:
                    changed = True
                    continue
                kept_elements.append(element)
                prev_was_page_break_only = True
                continue
            kept_elements.append(element)
            if _is_empty_paragraph(paragraph):
                # 空段不打断「连续分页符」判定（分页符夹空段仍可视为空白页风险）
                continue
            prev_was_page_break_only = False
            continue
        kept_elements.append(element)
        prev_was_page_break_only = False

    if not changed:
        return False

    _replace_body_elements(body, kept_elements)
    return True


def paragraph_ends_page(paragraph: Paragraph) -> bool:
    """
    段落是否结束当前页：段内分页符，或段末「下一页 / 奇数页 / 偶数页」分节符。

    未写 ``w:type`` 的分节符按 OOXML 默认 ``nextPage`` 处理。``continuous`` 不分页。
    """
    element = paragraph._element
    for br in element.xpath(".//w:br"):
        if br.get(qn("w:type")) == "page":
            return True
    for sect in element.xpath("./w:pPr/w:sectPr"):
        type_nodes = sect.xpath("./w:type")
        if not type_nodes:
            return True
        val = type_nodes[0].get(qn("w:val")) or "nextPage"
        if val in {"nextPage", "oddPage", "evenPage"}:
            return True
    return False


def is_page_break_only_paragraph(paragraph: Paragraph) -> bool:
    """
    段落无可见文本且仅含分页符（易形成空白页）；含 Word 域或分节符则不视为可删空白页。

    分节符段落往往同时带分页符（「下一页」分节），删掉它等同于删掉该节的页面设置。
    """
    if paragraph.text.strip():
        return False
    if _paragraph_has_word_field(paragraph):
        return False
    if _paragraph_carries_section_properties(paragraph):
        return False
    return _has_page_break_in_paragraph(paragraph)


def is_toc_or_field_paragraph(paragraph: Paragraph) -> bool:
    """目录相关样式或含域的段落（清洗时必须保留）。"""
    return _is_toc_style_paragraph(paragraph) or _paragraph_has_word_field(paragraph)


def is_heading_paragraph(paragraph: Paragraph) -> bool:
    """
    段落是否为可参与「空标题清理」的大纲标题。

    图/表题注样式名常含「标题」（如 ``表格标题``、``正文图标题``），但不是章节标题；
    若当作标题，无字的题注段（只承载流程图 OLE / 图片）会被误删。
    """
    style = getattr(paragraph, "style", None)
    while style is not None:
        style_name = getattr(style, "name", "")
        if style_name and _style_name_looks_like_heading(str(style_name)):
            return True
        style = getattr(style, "base_style", None)

    for style_element in paragraph._element.xpath(".//w:pStyle"):
        value = style_element.get(qn("w:val"))
        if value and _style_name_looks_like_heading(value):
            return True

    return bool(paragraph._element.xpath(".//w:outlineLvl"))


def _style_name_looks_like_heading(style_name: str) -> bool:
    """样式名是否像章节标题；排除图/表题注与 Caption。"""
    text = style_name.strip()
    if not text:
        return False
    lower_name = text.lower()
    if _is_caption_style_name(text, lower_name):
        return False
    return "heading" in lower_name or "标题" in text


def _is_caption_style_name(style_name: str, lower_name: str | None = None) -> bool:
    """图/表题注样式：含「表格标题」「图标题」等，或英文 Caption。"""
    lowered = lower_name if lower_name is not None else style_name.lower()
    if "caption" in lowered:
        return True
    caption_markers = (
        "表格标题",
        "表标题",
        "图标题",
        "正文图标题",
        "图片标题",
        "题注",
    )
    return any(marker in style_name for marker in caption_markers)


def _should_remove_as_empty_heading(paragraph: Paragraph) -> bool:
    """
    是否应按空标题删除。

    只删「确认是空白脚手架」或「仅编号且无结构内容」的大纲标题；
    目录/域/分节符/任何非脚手架内容一律保留。
    """
    if is_toc_or_field_paragraph(paragraph):
        return False
    if not is_heading_paragraph(paragraph):
        return False
    if _is_structurally_blank_paragraph(paragraph):
        return True
    # 仅编号标题：必须仍然「除文字外无结构内容」，避免删掉带图的伪标题段。
    if _is_only_number_paragraph(paragraph) and _paragraph_has_only_text_scaffold(paragraph):
        return True
    return False


def _is_empty_paragraph(paragraph: Paragraph) -> bool:
    """
    段落是否可作为「空行」删除。

    采用结构白名单：只有纯空白脚手架才为 True。``paragraph.text`` 为空不足以判定——
    子文档嵌套、OLE 流程图、分节符、域都可能没有可见文字。
    """
    return _is_structurally_blank_paragraph(paragraph)


def _is_structurally_blank_paragraph(paragraph: Paragraph) -> bool:
    """
    段落 XML 是否全部是可安全删除的空白脚手架。

    规则（默认保留，白名单才删）：

    1. 出现非 Word 主命名空间节点 → 有内容（VML/DrawingML/Math/mc…）；
    2. 出现已知内容标签（drawing/object/tbl/sectPr/域…）→ 有内容；
    3. 出现不在脚手架白名单、且不在 ``pPr``/``rPr`` 属性子树内的 ``w:`` 节点 → 有内容
       （未知 run 内容 fail-closed，避免再靠黑名单追新标签）；
    4. ``w:t`` 含非空白文字 → 有内容；
    5. 分页符 ``w:br[@w:type='page']`` → 有内容（空白页逻辑另处理）。
    """
    return _scan_paragraph_structure(paragraph) == "blank"


def _paragraph_has_only_text_scaffold(paragraph: Paragraph) -> bool:
    """段落除文字/空白脚手架外，没有图片、域、分节等结构内容。"""
    return _scan_paragraph_structure(paragraph) in {"blank", "text_only"}


def _scan_paragraph_structure(paragraph: Paragraph) -> str:
    """
    扫描段落结构。

    Returns:
        ``blank``：可删空行；
        ``text_only``：仅有文字 + 脚手架（可用于「仅编号标题」）；
        ``content``：含必须保留的结构。
    """
    root = paragraph._element
    has_text = False
    for node in root.iter():
        if node is root:
            continue
        tag = node.tag
        if not isinstance(tag, str):
            continue
        ns, local = _split_tag(tag)
        if ns and ns != _WML_NS:
            return "content"
        if local in _CONTENT_LOCALS:
            return "content"
        # docxtpl 子文档会把整段正文嵌进外层 w:t，形成嵌套 w:p —— 绝不能当脚手架。
        if local == "p":
            return "content"
        if local == "br" and node.get(qn("w:type")) == "page":
            return "content"
        if local == "t":
            if (node.text or "").strip():
                has_text = True
            continue
        if local in _BLANK_SCAFFOLD_LOCALS:
            continue
        if _is_under_property_container(node, root):
            # pPr / rPr 下的字体、缩进、加粗等纯样式属性，不影响「是否空段」。
            continue
        # 未知的 w: 内容节点：fail-closed，宁可留下空行，不可丢内容。
        return "content"
    return "text_only" if has_text else "blank"


def _split_tag(tag: str) -> tuple[str, str]:
    """把 ``{ns}local`` 拆成命名空间与本地名；无命名空间时 ns 为空串。"""
    if tag.startswith("{") and "}" in tag:
        ns, local = tag[1:].split("}", 1)
        return ns, local
    return "", tag


def _is_under_property_container(node: Any, root: Any) -> bool:
    """节点是否位于 ``w:pPr`` / ``w:rPr`` 子树（纯样式，可忽略）。"""
    current = node.getparent() if node is not root else None
    while current is not None and current is not root:
        _ns, local = _split_tag(current.tag) if isinstance(current.tag, str) else ("", "")
        if local in {"pPr", "rPr"}:
            return True
        current = current.getparent()
    return False


def _paragraph_carries_section_properties(paragraph: Paragraph) -> bool:
    """
    段落是否承载分节符（``w:pPr/w:sectPr``）。

    这样的段落即使没有任何文字，也是页面设置的唯一载体：删除它会让该节的横向排版、
    页边距与页眉页脚关系一并消失，所以清洗阶段必须视同「非空」保留。
    """
    return bool(paragraph._element.xpath("./w:pPr/w:sectPr"))


def _paragraph_has_embedded_content(paragraph: Paragraph) -> bool:
    """
    段落是否含必须保留的非文字结构（供测试与调用方显式查询）。

    与 :func:`_is_structurally_blank_paragraph` 互补：非 blank 且扫描结果为 content。
    """
    return _scan_paragraph_structure(paragraph) == "content"


def _paragraph_starts_new_page(paragraph: Paragraph) -> bool:
    """段落带 ``w:pageBreakBefore``，自身起于新页（其前内容属于上一页）。"""
    return bool(paragraph._element.xpath("./w:pPr/w:pageBreakBefore"))


def _table_contains_any_keyword(table: Any, keywords: list[str]) -> bool:
    """表格内是否存在任一关键字子串（用于限定清理范围）。"""
    for row in table.rows:
        for cell in row.cells:
            text = cell.text or ""
            if any(k and k in text for k in keywords):
                return True
    return False


def _table_row_is_all_cells_empty(row: Any) -> bool:
    """
    行内每个单元格是否均为结构空白。

    不能只看 ``cell.text``：单元格里可能只有图片/OLE/嵌套表而无字。
    """
    for cell in row.cells:
        for paragraph in cell.paragraphs:
            if not _is_structurally_blank_paragraph(paragraph):
                return False
        # 单元格内嵌表格：有表即有内容
        if cell.tables:
            return False
    return True


def _remove_paragraph(paragraph: Paragraph) -> None:
    element = paragraph._element
    parent = element.getparent()
    if parent is not None:
        parent.remove(element)


def _replace_body_elements(body: Any, kept_elements: list[Any]) -> None:
    """按保留顺序重建 ``w:body`` 子元素。"""
    for element in list(body):
        body.remove(element)
    for element in kept_elements:
        body.append(element)


def _paragraph_has_word_field(paragraph: Paragraph) -> bool:
    """段落内是否含复杂域 / 简单域（``w:fldChar`` / ``w:instrText`` / ``w:fldSimple``）。"""
    element = paragraph._element
    if element.xpath(".//w:fldChar"):
        return True
    if element.xpath(".//w:instrText"):
        return True
    return bool(element.xpath(".//w:fldSimple"))


def _is_toc_style_paragraph(paragraph: Paragraph) -> bool:
    """段落样式是否为目录（TOC / 目录）。"""
    style = getattr(paragraph, "style", None)
    while style is not None:
        style_name = str(getattr(style, "name", "") or "").lower()
        if "toc" in style_name or "目录" in style_name:
            return True
        style = getattr(style, "base_style", None)
    for style_element in paragraph._element.xpath(".//w:pStyle"):
        value = style_element.get(qn("w:val")) or ""
        lower = value.lower()
        if "toc" in lower or "目录" in value:
            return True
    return False


def _has_page_break_in_paragraph(paragraph: Paragraph) -> bool:
    for run in paragraph.runs:
        for element in run._element:
            if element.tag == qn("w:br") and element.get(qn("w:type")) == "page":
                return True
    return False


def _is_only_number_paragraph(paragraph: Paragraph) -> bool:
    """
    段落是否「只有编号、没有标题正文」（如 ``1.1``、``（1）``）。

    空段落不算「仅编号」：空标题是否可删由 :func:`_is_empty_paragraph` 判定。
    若这里把空串当成仅编号，会与「含图片/OLE 的非空判定」打架——
    ``_is_empty_paragraph`` 因内嵌图形返回 False，本函数却对空串返回 True，
    空标题清理仍会删掉流程图所在段。
    """
    text = paragraph.text.strip()
    if not text:
        return False
    patterns = [
        r"^[0-9]+[\.、．].*$",
        r"^[一二三四五六七八九十百千万]+[\.、．].*$",
        r"^[(（][0-9]+[)）].*$",
        r"^[A-Za-z][\.、．].*$",
        r"^第[一二三四五六七八九十0-9]+[章节条款项条节].*$",
        r"^[0-9]+\.[0-9]+.*$",
        r"^[0-9]+\.[0-9]+\.[0-9]+.*$",
    ]
    for pattern in patterns:
        if not re.match(pattern, text):
            continue
        cleaned = re.sub(
            r"^[0-9一二三四五六七八九十百千万A-Za-z第章节条款项条节\.、．()（）\s]+",
            "",
            text,
        ).strip()
        if not cleaned:
            return True
        if cleaned in {".", "、", "．", ":", "：", ";", "；"}:
            return True
        if re.match(r"^[^\w\u4e00-\u9fff]+$", cleaned):
            return True
    return False


__all__ = [
    "apply_postprocess",
    "collapse_extra_empty_paragraphs",
    "is_heading_paragraph",
    "is_page_break_only_paragraph",
    "is_toc_or_field_paragraph",
    "paragraph_ends_page",
    "postprocess_document",
    "remove_blank_pages",
    "remove_empty_headings",
    "remove_empty_table_rows",
]
