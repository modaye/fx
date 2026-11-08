"""多选 Word 转 PDF：默认输出名推导。"""

from __future__ import annotations

from fx.ui.document_actions.common import default_pdf_output_name


def test_default_pdf_output_name() -> None:
    assert default_pdf_output_name("报告.docx") == "报告.pdf"
    assert default_pdf_output_name("a.DOCM") == "a.pdf"
    assert default_pdf_output_name("*说明.docx") == "_说明.pdf"
