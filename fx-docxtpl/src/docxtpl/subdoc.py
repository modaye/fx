# -*- coding: utf-8 -*-
"""
Created : 2021-07-30

@author: Eric Lapouyade

FX fork：子文档合并默认 ``preserve_styles=True``，避免内置 Heading 等样式被主模板冲掉。
"""

import random
import re
from copy import deepcopy

from docx import Document
from docx.enum.style import WD_STYLE_TYPE
from docx.oxml import CT_SectPr
from docx.oxml import parse_xml
from docx.opc.constants import RELATIONSHIP_TYPE as RT
from docxcompose.composer import Composer
from docxcompose.properties import CustomProperties
from docxcompose.utils import NS
from docxcompose.utils import xpath
from lxml import etree

_W_NS = "http://schemas.openxmlformats.org/wordprocessingml/2006/main"


def _local_name(element) -> str:
    return element.tag.split("}")[-1]


def _direct_children(containers, allowed: frozenset[str]):
    """取容器的直接子元素。``containers`` 来自 xpath，空则没有可继承的属性。"""
    if not containers:
        return []
    return [
        child
        for child in containers[0]
        if _local_name(child) in allowed
    ]


def _style_by_id(styles_element, style_id: str | None):
    if not style_id:
        return None
    found = xpath(styles_element, './w:style[@w:styleId="%s"]' % style_id)
    return found[0] if found else None


def _donor_children(style_element, container_name: str, allowed: frozenset[str]):
    if style_element is None:
        return []
    return _direct_children(xpath(style_element, "./w:%s" % container_name), allowed)


def _merge_missing_attributes(destination, source) -> None:
    """同一元素已存在时，只补它还没有的属性（例如已有段前、缺行距）。"""
    for key, value in source.attrib.items():
        if key not in destination.attrib:
            destination.set(key, value)


def _fill_missing_properties(element, container_name: str, primary, fallback) -> None:
    """把 ``primary`` 里本元素还没有的属性补上，不够再用来源 ``fallback``。"""
    containers = xpath(element, "./w:%s" % container_name)
    container = containers[0] if containers else None
    by_name = {}
    if container is not None:
        for child in container:
            by_name[_local_name(child)] = child
    created = []
    for source in (primary, fallback):
        for child in source:
            name = _local_name(child)
            current = by_name.get(name)
            if current is None:
                current = deepcopy(child)
                by_name[name] = current
                created.append(current)
            elif name == "spacing":
                _merge_missing_attributes(current, child)
    if not created:
        return
    if container is None:
        container = parse_xml(
            '<w:%s xmlns:w="%s"/>' % (container_name, _W_NS)
        )
        # 样式上的 pPr/rPr 必须跟在 name、basedOn 后面，不能插到最前。
        if _local_name(element) == "style":
            element.append(container)
        else:
            element.insert(0, container)
    for child in created:
        container.append(child)


def _document_line_pitch(doc) -> str | None:
    """子文档页面行网格的行距，单位是缇。没有行网格时返回 ``None``。"""
    try:
        settings = doc.part.part_related_by(RT.SETTINGS)
    except KeyError:
        return None
    grids = xpath(settings.element, "./w:docGrid")
    if not grids:
        return None
    return grids[0].get("{%s}linePitch" % NS["w"])


def _element_has_line_spacing(element) -> bool:
    return bool(xpath(element, "./w:pPr/w:spacing/@w:line"))


def _style_chain_has_line_spacing(styles_element, style_id: str) -> bool:
    seen: set[str] = set()
    current = style_id
    while current and current not in seen:
        seen.add(current)
        style = _style_by_id(styles_element, current)
        if style is None:
            return False
        if xpath(style, "./w:pPr/w:spacing/@w:line"):
            return True
        based_on = xpath(style, "./w:basedOn/@w:val")
        current = based_on[0] if based_on else None
    return False


def _pin_line_box(paragraph, styles_element, line_pitch: str | None) -> None:
    """不让这段跟着主模板的行网格变高。子文档自己的行网格写成最小行距。"""
    containers = xpath(paragraph, "./w:pPr")
    if containers:
        p_pr = containers[0]
    else:
        p_pr = parse_xml('<w:pPr xmlns:w="%s"/>' % _W_NS)
        paragraph.insert(0, p_pr)
    if not xpath(p_pr, "./w:snapToGrid"):
        p_pr.append(
            parse_xml('<w:snapToGrid xmlns:w="%s" w:val="0"/>' % _W_NS)
        )
    if _element_has_line_spacing(paragraph):
        return
    style_ids = xpath(paragraph, "./w:pPr/w:pStyle/@w:val")
    if style_ids and _style_chain_has_line_spacing(styles_element, style_ids[0]):
        return
    if not line_pitch:
        return
    spacing = xpath(p_pr, "./w:spacing")
    if spacing:
        spacing[0].set("{%s}line" % NS["w"], line_pitch)
        spacing[0].set("{%s}lineRule" % NS["w"], "atLeast")
        return
    p_pr.append(
        parse_xml(
            '<w:spacing xmlns:w="%s" w:line="%s" w:lineRule="atLeast"/>'
            % (_W_NS, line_pitch)
        )
    )


class SubdocComposer(Composer):
    """
    把子文档的部件挂到主文档上，供 Jinja 插入 XML。

    ``preserve_styles=True``（FX 默认）时，与主模板同名但定义不同的样式会复制改名，
    段落仍指向子文档原有外观；为 False 时行为与上游一致（主模板样式优先）。

    另补一刀：docxcompose 复制样式后不会重写 ``w:basedOn`` / ``w:next`` / ``w:link``。
    中文 Word 里 Normal 常见 ``styleId=a``，而主模板的 ``a`` 可能是别的样式
    （例如「正文图标题」且居中），不重写就会出现「加粗保留了、对齐变成居中」。

    表格上还有三处上游缺陷，在这里改掉：

    - ``preserve_styles`` 命中同名样式时，上游把元素里**全部**样式引用改成
      当前这一个样式。表头「居中、小字号、紧行距」和单元格「无间隔」会被收成
      最后一种，居中变靠左，行距变大。
    - 同一次 ``add_numberings`` 不递增 ``numId``，表格里各自「重新开始于 1」
      的列表会合成一套，变成继续编号。
    - ``restart_first_numbering`` 会把表格里第一处编号套到该元素第一个段落上。
      表头本来没有编号，合并后会凭空冒出序号。新编号实例已经各自从抽象编号的
      起始值开始，子文档合并不再做这步重启。

    没有直接写明的对齐、行距会随主模板正文和页面行网格改变。挂载前把子文档
    样式链上的这些属性写进样式或段落，并关掉随主模板行网格吸附。同一 ``numId``
    的段落仍共用一套编号，这是原文的连续编号，不去拆开。
    """

    def __init__(self, doc, preserve_styles=True):
        super().__init__(doc, preserve_styles=preserve_styles)
        self._current_preserved_styles = {}
        # 见类文档：避免把编号写进没有编号的表头。
        self.restart_numbering = False

    def attach_parts(self, doc, remove_property_fields=True):
        """Attach docx parts instead of appending the whole document
        thus subdoc insertion can be delegated to jinja2"""
        self.reset_reference_mapping()
        # 每次挂载清空本轮映射，避免同一 Composer 多次嵌入时串样式。
        self._current_preserved_styles = {}

        # Remove custom property fields but keep the values
        if remove_property_fields:
            cprops = CustomProperties(doc)
            for name in cprops.keys():
                cprops.dissolve_fields(name)

        self._create_style_id_mapping(doc)
        self._anchor_inherited_format(doc)

        for element in doc.element.body:
            if isinstance(element, CT_SectPr):
                continue
            self.add_referenced_parts(doc.part, self.doc.part, element)
            self.add_styles(doc, element)
            self.add_numberings(doc, element)
            self.restart_first_numbering(doc, element)
            self.add_images(doc, element)
            self.add_diagrams(doc, element)
            self.add_shapes(doc, element)
            self.add_footnotes(doc, element)
            self.remove_header_and_footer_references(doc, element)

        self.add_styles_from_other_parts(doc)
        self.renumber_bookmarks()
        self.renumber_docpr_ids()
        self.renumber_nvpicpr_ids()
        self.fix_section_types(doc)

    # 写进样式/段落的直接格式。编号定义不内联，避免表头被样式链上的 numPr 带上序号。
    _PPR_ANCHOR_TAGS = frozenset({"jc", "spacing", "ind", "contextualSpacing"})
    _RPR_ANCHOR_TAGS = frozenset({"sz", "szCs", "rFonts", "b", "i", "color"})

    def _anchor_inherited_format(self, doc):
        """把子文档继承来的对齐、行距、字号固定下来，避免改跟主模板。

        没有段落样式的段落，以及「自己没写、靠正文样式继承」的样式，合并后
        都会改用主模板的正文。页面行网格同样会把没写明行距的段落拉高。
        """
        styles_element = doc.styles.element
        defaults = {
            "pPr": _direct_children(
                xpath(styles_element, "./w:docDefaults/w:pPrDefault/w:pPr"),
                self._PPR_ANCHOR_TAGS,
            ),
            "rPr": _direct_children(
                xpath(styles_element, "./w:docDefaults/w:rPrDefault/w:rPr"),
                self._RPR_ANCHOR_TAGS,
            ),
        }
        styles = xpath(styles_element, "./w:style")
        done: set[str] = set()
        pending = list(styles)
        for _ in range(len(pending) + 1):
            if not pending:
                break
            rest = []
            for style in pending:
                style_id = style.get("{%s}styleId" % NS["w"])
                if style_id is not None:
                    style_id = str(style_id)
                based_on = xpath(style, "./w:basedOn/@w:val")
                parent_id = str(based_on[0]) if based_on else None
                if parent_id and _style_by_id(styles_element, parent_id) is None:
                    parent_id = None
                if parent_id and parent_id not in done:
                    rest.append(style)
                    continue
                parent = _style_by_id(styles_element, parent_id) if parent_id else None
                _fill_missing_properties(
                    style,
                    "pPr",
                    _donor_children(parent, "pPr", self._PPR_ANCHOR_TAGS),
                    defaults["pPr"],
                )
                _fill_missing_properties(
                    style,
                    "rPr",
                    _donor_children(parent, "rPr", self._RPR_ANCHOR_TAGS),
                    defaults["rPr"],
                )
                if style_id:
                    done.add(style_id)
            if len(rest) == len(pending):
                break
            pending = rest

        default_style = doc.styles.default(WD_STYLE_TYPE.PARAGRAPH)
        default_element = default_style.element if default_style is not None else None
        default_ppr = _donor_children(default_element, "pPr", self._PPR_ANCHOR_TAGS) or defaults["pPr"]
        default_rpr = _donor_children(default_element, "rPr", self._RPR_ANCHOR_TAGS) or defaults["rPr"]
        line_pitch = _document_line_pitch(doc)

        for paragraph in xpath(doc.element, ".//w:p"):
            style_ids = xpath(paragraph, "./w:pPr/w:pStyle/@w:val")
            if not style_ids:
                _fill_missing_properties(paragraph, "pPr", default_ppr, ())
                for run in xpath(paragraph, "./w:r|./w:hyperlink/w:r|./w:ins/w:r"):
                    if xpath(run, "./w:rPr/w:rStyle"):
                        continue
                    _fill_missing_properties(run, "rPr", default_rpr, ())
            _pin_line_box(paragraph, styles_element, line_pitch)

    def add_styles(self, doc, element):
        """挂载样式后，按原样式逐个重写引用，并修正新建样式的 basedOn/next/link。"""
        before_ids = {style.style_id for style in self.doc.styles}
        # 上游会把元素内所有样式引用改成「最后处理的那个样式」，先记下原值。
        original_refs = [
            (ref, ref.val)
            for ref in xpath(element, ".//w:tblStyle|.//w:pStyle|.//w:rStyle")
        ]
        super().add_styles(doc, element)
        for ref, original in original_refs:
            if not original:
                continue
            mapped = self.mapped_style_id(original)
            preserved = self._current_preserved_styles.get(mapped)
            ref.val = preserved if preserved is not None else mapped
        for style in self.doc.styles:
            if style.style_id in before_ids:
                continue
            self._remap_style_references(style.element)

    def add_numberings(self, doc, element):
        """拷贝子文档编号，每个 ``numId`` 使用新的编号实例。

        与 ``Composer.add_numberings`` 的差别只在两处：编号 id 在循环内递增，
        以及只在当前 ``w:num`` 上取 ``abstractNumId``（不用从文档根开始的 ``//``）。
        """
        num_ids = set(n.val for n in xpath(element, ".//w:numId"))
        if not num_ids:
            return

        next_num_id, next_anum_id = self._next_numbering_ids()
        src_numbering_part = doc.part.numbering_part

        for num_id in num_ids:
            if num_id in self.num_id_mapping or num_id in (0, "0"):
                continue

            res = src_numbering_part.element.xpath('.//w:num[@w:numId="%s"]' % num_id)
            if not res:
                continue
            num_element = deepcopy(res[0])
            num_element.numId = next_num_id
            self.num_id_mapping[num_id] = next_num_id

            anum_nodes = num_element.xpath("./w:abstractNumId")
            if not anum_nodes:
                next_num_id += 1
                continue
            anum_id = anum_nodes[0]
            if anum_id.val not in self.anum_id_mapping:
                res = src_numbering_part.element.xpath(
                    './/w:abstractNum[@w:abstractNumId="%s"]' % anum_id.val
                )
                if not res:
                    next_num_id += 1
                    continue
                anum_element = deepcopy(res[0])
                self.anum_id_mapping[anum_id.val] = next_anum_id
                anum_id.val = next_anum_id
                anum_element.set("{%s}abstractNumId" % NS["w"], str(next_anum_id))
                nsid = anum_element.find(".//w:nsid", NS)
                if nsid is not None:
                    nsid.set(
                        "{%s}val" % NS["w"],
                        "{0:08X}".format(int(10**8 * random.random())),
                    )
                self._insert_abstract_num(anum_element)
                next_anum_id += 1
            else:
                anum_id.val = self.anum_id_mapping[anum_id.val]

            self._insert_num(num_element)
            next_num_id += 1

        for num_id_ref in xpath(element, ".//w:numId"):
            num_id_ref.val = self.num_id_mapping.get(num_id_ref.val, num_id_ref.val)

    def _remap_style_references(self, style_element):
        """
        将样式元素上的 ``basedOn`` / ``next`` / ``link`` 从子文档 styleId
        映射到主文档对应 styleId（按样式名），避免 styleId 撞车。

        若同名样式在本轮 ``preserve_styles`` 中被复制改名，则指向该副本。
        """
        w_val = "{%s}val" % NS["w"]
        for ref in xpath(style_element, "./w:basedOn|./w:next|./w:link"):
            old_id = ref.val if hasattr(ref, "val") else ref.get(w_val)
            if not old_id:
                continue
            mapped_id = self.mapped_style_id(old_id)
            preserved = self._current_preserved_styles.get(mapped_id)
            new_id = preserved if preserved is not None else mapped_id
            if not new_id or new_id == old_id:
                continue
            if hasattr(ref, "val"):
                ref.val = new_id
            else:
                ref.set(w_val, new_id)

    def add_diagrams(self, doc, element):
        # While waiting docxcompose 1.3.3
        dgm_rels = xpath(element, ".//dgm:relIds[@r:dm]")
        for dgm_rel in dgm_rels:
            for item, rt_type in (
                ("dm", RT.DIAGRAM_DATA),
                ("lo", RT.DIAGRAM_LAYOUT),
                ("qs", RT.DIAGRAM_QUICK_STYLE),
                ("cs", RT.DIAGRAM_COLORS),
            ):
                dm_rid = dgm_rel.get("{%s}%s" % (NS["r"], item))
                dm_part = doc.part.rels[dm_rid].target_part
                new_rid = self.doc.part.relate_to(dm_part, rt_type)
                dgm_rel.set("{%s}%s" % (NS["r"], item), new_rid)


class Subdoc(object):
    """Class for subdocument to insert into master document"""

    def __init__(self, tpl, docpath=None, preserve_styles=True):
        self.tpl = tpl
        self.docx = tpl.get_docx()
        self.subdocx = Document(docpath)
        if docpath:
            compose = SubdocComposer(self.docx, preserve_styles=preserve_styles)
            compose.attach_parts(self.subdocx)
        else:
            self.subdocx._part = self.docx._part

    def __getattr__(self, name):
        return getattr(self.subdocx, name)

    def _get_xml(self):
        if self.subdocx.element.body.sectPr is not None:
            self.subdocx.element.body.remove(self.subdocx.element.body.sectPr)
        xml = re.sub(
            r"</?w:body[^>]*>",
            "",
            etree.tostring(
                self.subdocx.element.body, encoding="unicode", pretty_print=False
            ),
        )
        return xml

    def __unicode__(self):
        return self._get_xml()

    def __str__(self):
        return self._get_xml()

    def __html__(self):
        return self._get_xml()
