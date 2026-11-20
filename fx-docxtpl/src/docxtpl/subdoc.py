# -*- coding: utf-8 -*-
"""
Created : 2021-07-30

@author: Eric Lapouyade

FX fork：子文档合并默认 ``preserve_styles=True``，避免内置 Heading 等样式被主模板冲掉。
"""

from docx import Document
from docx.oxml import CT_SectPr
from docx.opc.constants import RELATIONSHIP_TYPE as RT
from docxcompose.properties import CustomProperties
from docxcompose.utils import xpath
from docxcompose.composer import Composer
from docxcompose.utils import NS
from lxml import etree
import re


class SubdocComposer(Composer):
    """
    把子文档的部件挂到主文档上，供 Jinja 插入 XML。

    ``preserve_styles=True``（FX 默认）时，与主模板同名但定义不同的样式会复制改名，
    段落仍指向子文档原有外观；为 False 时行为与上游一致（主模板样式优先）。

    另补一刀：docxcompose 复制样式后不会重写 ``w:basedOn`` / ``w:next`` / ``w:link``。
    中文 Word 里 Normal 常见 ``styleId=a``，而主模板的 ``a`` 可能是别的样式
    （例如「正文图标题」且居中），不重写就会出现「加粗保留了、对齐变成居中」。
    """

    def __init__(self, doc, preserve_styles=True):
        super().__init__(doc, preserve_styles=preserve_styles)
        self._current_preserved_styles = {}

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

    def add_styles(self, doc, element):
        """挂载样式后，把新写入样式的 basedOn/next/link 映射到主文档 styleId。"""
        before_ids = {style.style_id for style in self.doc.styles}
        super().add_styles(doc, element)
        for style in self.doc.styles:
            if style.style_id in before_ids:
                continue
            self._remap_style_references(style.element)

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
