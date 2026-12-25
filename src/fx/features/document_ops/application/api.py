"""文档操作 Application API。

界面和其他 Feature 通过这里调用文档用例，不直接导入文档操作的基础设施模块。
"""

from fx.features.document_ops.infrastructure.document_ops import (
    convert_office_to_pdf,
    is_excel_pdf_source,
    merge_docx_files,
    merge_pdf_files,
    recover_after_docx_to_pdf_worker_abort,
)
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
from fx.features.document_ops.infrastructure.docx_integrity import (
    DocxIntegrityTaskResult,
    collect_docx_files_in_subtree,
    is_docx_bytes_healthy,
)
from fx.features.document_ops.infrastructure.docx_preview_http import DocxPreviewAssetServer
from fx.features.document_ops.infrastructure.word_compare import (
    WordCompareResult,
    WordCompareUnavailableError,
    WordPreview,
    WordPreviewBox,
    WordPreviewPage,
    build_embedded_preview,
    compare_docx_paths,
    ensure_word_diff_available,
    export_marked_docx,
    format_change_list,
)

__all__ = [
    "DocxCertificateText",
    "DocxImageExtractError",
    "DocxIntegrityTaskResult",
    "DocxPreviewAssetServer",
    "DocxTextExtractError",
    "WordCompareResult",
    "WordCompareUnavailableError",
    "WordPreview",
    "WordPreviewBox",
    "WordPreviewPage",
    "build_embedded_preview",
    "collect_docx_files_in_subtree",
    "compare_docx_paths",
    "convert_office_to_pdf",
    "ensure_word_diff_available",
    "enumerate_docx_images",
    "export_marked_docx",
    "extract_certificate_text",
    "format_change_list",
    "is_docx_bytes_healthy",
    "is_excel_pdf_source",
    "merge_docx_files",
    "merge_pdf_files",
    "read_docx_image",
    "recover_after_docx_to_pdf_worker_abort",
]
