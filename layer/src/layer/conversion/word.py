"""Word 转 PDF（通过 COM 接口）。"""

from __future__ import annotations

import pathlib

from layer.conversion.office_session import export_word_to_pdf


def word2pdf(docx_path: str | pathlib.Path, pdf_path: str | pathlib.Path) -> None:
    """
    使用 Word COM 将文档导出为 PDF（含标题书签）。

    在批处理会话内会复用同一 Word 应用实例。

    Args:
        docx_path: Word 文件路径。
        pdf_path: 输出 PDF 路径。

    Raises:
        RuntimeError: Word 导出失败时抛出。
    """
    target = pathlib.Path(pdf_path).resolve()
    target.parent.mkdir(parents=True, exist_ok=True)
    export_word_to_pdf(docx_path, target)
