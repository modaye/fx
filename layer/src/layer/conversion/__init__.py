"""文档转换与双层 PDF 生成。"""

from layer.conversion.formats import (
    FILE_DIALOG_FILTER,
    SUPPORTED_EXTENSIONS,
    get_file_type_label,
    is_excel,
    is_supported,
    is_word,
)
from layer.conversion.office_session import begin_batch, end_batch
from layer.conversion.task import convert_office_to_pdf, run_task


class OfficeSession:
    """Office COM 批处理会话（批处理期间复用 Word/Excel 实例）。"""

    begin = staticmethod(begin_batch)
    end = staticmethod(end_batch)


__all__ = [
    "FILE_DIALOG_FILTER",
    "OfficeSession",
    "SUPPORTED_EXTENSIONS",
    "begin_batch",
    "convert_office_to_pdf",
    "end_batch",
    "get_file_type_label",
    "is_excel",
    "is_supported",
    "is_word",
    "run_task",
]
