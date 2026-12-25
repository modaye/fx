"""文档操作 Feature 的应用层入口。"""

from fx.features.document_ops.application.api import (
    DocxCertificateText,
    DocxImageExtractError,
    DocxTextExtractError,
    enumerate_docx_images,
    extract_certificate_text,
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
