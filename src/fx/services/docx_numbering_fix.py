"""
修补部分无 numbering 片段的 docx，避免 python-docx / docxtpl 合并子文档时访问失败。

自 py-tplx ``utils/numbering_fix.py`` 精简迁移。
"""

from __future__ import annotations

from pathlib import Path

from docx import Document
from docx.opc.constants import RELATIONSHIP_TYPE as RT
from docx.opc.packuri import PackURI
from docx.oxml import parse_xml
from docx.parts.numbering import NumberingPart

from docx.opc.constants import CONTENT_TYPE as CT


def _ensure_numbering_part(doc: Document) -> None:
    try:
        doc.part.part_related_by(RT.NUMBERING)
        return
    except KeyError:
        pass

    numbering_xml = (
        '<w:numbering xmlns:wpc="http://schemas.microsoft.com/office/word/2010/wordprocessingCanvas"'
        ' xmlns:mo="http://schemas.microsoft.com/office/mac/office/2008/main"'
        ' xmlns:mc="http://schemas.openxmlformats.org/markup-compatibility/2006"'
        ' xmlns:mv="urn:schemas-microsoft-com:mac:vml"'
        ' xmlns:o="urn:schemas-microsoft-com:office:office"'
        ' xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships"'
        ' xmlns:m="http://schemas.openxmlformats.org/officeDocument/2006/math"'
        ' xmlns:v="urn:schemas-microsoft-com:vml"'
        ' xmlns:wp14="http://schemas.microsoft.com/office/word/2010/wordprocessingDrawing"'
        ' xmlns:wp="http://schemas.openxmlformats.org/drawingml/2006/wordprocessingDrawing"'
        ' xmlns:w10="urn:schemas-microsoft-com:office:word"'
        ' xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main"'
        ' xmlns:w14="http://schemas.microsoft.com/office/word/2010/wordml"'
        ' xmlns:wpg="http://schemas.microsoft.com/office/word/2010/wordprocessingGroup"'
        ' xmlns:wpi="http://schemas.microsoft.com/office/word/2010/wordprocessingInk"'
        ' xmlns:wne="http://schemas.microsoft.com/office/word/2006/wordml"'
        ' xmlns:wps="http://schemas.microsoft.com/office/word/2010/wordprocessingShape"'
        "/>"
    )
    numbering_part = NumberingPart(
        partname=PackURI("/word/numbering.xml"),
        content_type=CT.WML_NUMBERING,
        element=parse_xml(numbering_xml),
        package=doc.part.package,
    )
    doc.part.relate_to(numbering_part, RT.NUMBERING)


def prepare_doc(path: str | Path) -> Path:
    """就地修补并保存，返回路径。"""
    p = Path(path)
    doc = Document(str(p))
    _ensure_numbering_part(doc)
    doc.save(str(p))
    return p


__all__ = ["prepare_doc"]
