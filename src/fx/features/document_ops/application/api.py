"""文档操作 Application API。

证件扫描等其他 Feature 通过这里读取 Word 正文和内嵌图片，
不直接导入文档操作的基础设施模块。
"""

from fx.features.document_ops.infrastructure.docx_certificate_text import (
    DocxCertificateText,
    DocxTextExtractError,
    extract_certificate_text,
)
from fx.features.document_ops.infrastructure.docx_embedded_images import (
    DocxImageExtractError,
    enumerate_docx_images,
    read_docx_image,
)

__all__ = [
    "DocxCertificateText",
    "DocxImageExtractError",
    "DocxTextExtractError",
    "enumerate_docx_images",
    "extract_certificate_text",
    "read_docx_image",
]
