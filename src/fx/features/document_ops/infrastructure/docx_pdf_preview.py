"""将 ``.docx`` 转为 PDF 以供 QtPdf 预览（默认路径：``docx2pdf``）。"""

from __future__ import annotations

import os
import tempfile
from pathlib import Path

from loguru import logger


def convert_docx_file_to_pdf_file(docx_path: Path, pdf_path: Path) -> None:
    """
    调用 ``docx2pdf`` 转换。

    Note:
        Windows 下依赖本机 Microsoft Word；其它平台行为以 ``docx2pdf`` 为准。
    """
    from docx2pdf import convert

    convert(str(docx_path.resolve()), str(pdf_path.resolve()))
    logger.debug("word to pdf file converted.: {}", pdf_path)

def convert_docx_file_to_temp_pdf(docx_path: Path, *, prefix: str = "fx_docx_pdf_") -> Path:
    """转换并返回临时 ``.pdf`` 路径（调用方负责在使用后删除文件）。"""
    fd, tmp = tempfile.mkstemp(prefix=prefix, suffix=".pdf")
    os.close(fd)
    out = Path(tmp)
    try:
        convert_docx_file_to_pdf_file(docx_path, out)
    except Exception:
        try:
            out.unlink(missing_ok=True)
        except OSError:
            pass
        raise
    logger.debug(
        "word 转换完成: {}", out
    )
    return out


__all__ = ["convert_docx_file_to_pdf_file", "convert_docx_file_to_temp_pdf"]
