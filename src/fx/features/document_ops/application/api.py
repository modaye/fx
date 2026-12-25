"""文档操作 Application API。

纯解析函数从 Domain 转出，不包装成空 Use Case。
转换、合并、比对和完整性检查走 Use Case。
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

from fx.core.vfs.service import VirtualFsService
from fx.features.document_ops.application.dtos import (
    DocxIntegrityTaskResult,
    WordCompareResult,
    WordCompareUnavailableError,
    WordPreview,
    WordPreviewBox,
    WordPreviewPage,
)
from fx.features.document_ops.application.ports.document_ops import DocumentOpsPort
from fx.features.document_ops.application.use_cases.document_ops import (
    CheckDocxIntegrity,
    CompareDocuments,
    ConvertOffice,
    MergeDocuments,
    PreviewDocument,
)
from fx.features.document_ops.domain.docx_certificate_text import (
    DocxCertificateText,
    DocxTextExtractError,
    extract_certificate_text,
)
from fx.features.document_ops.domain.docx_embedded_images import (
    DocxImageExtractError,
    enumerate_docx_images,
    read_docx_image,
)


def _port() -> DocumentOpsPort:
    from fx.features.document_ops.composition import document_ops_port

    return document_ops_port()


def convert_office_to_pdf(source_path: Path, pdf_path: Path, **kwargs: Any) -> Path:
    """按扩展名将 Word 或 Excel 转为普通 PDF。"""
    return ConvertOffice(_port()).execute(source_path, pdf_path, **kwargs)


def is_excel_pdf_source(path: Path | str) -> bool:
    """是否为可导出为普通 PDF 的 Excel 扩展名。纯判断，不包装成空 Use Case。"""
    return _port().is_excel_pdf_source(path)


def recover_after_docx_to_pdf_worker_abort() -> None:
    """强制终止转换线程后释放可能残留的锁。"""
    ConvertOffice(_port()).recover_abort()


def merge_docx_files(source_paths: list[Path], output_path: Path, **kwargs: Any) -> Path:
    """合并多份 Word。"""
    return MergeDocuments(_port()).merge_docx(source_paths, output_path, **kwargs)


def merge_pdf_files(source_paths: list[Path], output_path: Path, **kwargs: Any) -> Path:
    """合并多份 PDF。"""
    return MergeDocuments(_port()).merge_pdf(source_paths, output_path, **kwargs)


def collect_docx_files_in_subtree(vfs: VirtualFsService, folder_id: str) -> list[Any]:
    """返回某文件夹子树内所有 Word 文件节点。"""
    return CheckDocxIntegrity(_port()).collect(vfs, folder_id)


def is_docx_bytes_healthy(data: bytes) -> bool:
    """判断是否为可打开的 OOXML Word。纯解析，不包装成空 Use Case。"""
    return _port().is_docx_bytes_healthy(data)


def ensure_word_diff_available() -> None:
    """确认 Word 比对扩展可导入。"""
    CompareDocuments(_port()).ensure_available()


def compare_docx_paths(left: Path, right: Path) -> WordCompareResult:
    """比较两份本机 Word 的可见文字。"""
    return CompareDocuments(_port()).compare(left, right)


def export_marked_docx(left: Path, right: Path, output: Path) -> int:
    """写出带修订标记的新 DOCX。"""
    return CompareDocuments(_port()).export_marked(left, right, output)


def build_embedded_preview(left: Path, right: Path) -> WordPreview:
    """生成嵌入预览。"""
    return CompareDocuments(_port()).preview(left, right)


def format_change_list(result: WordCompareResult) -> str:
    """把比较结果格式化成可读纯文本。"""
    return CompareDocuments(_port()).format_changes(result)


class DocxPreviewAssetServer:
    """Word 预览资源服务门面。"""

    def __init__(self, docx_path: Path, **kwargs: Any) -> None:
        self._inner = PreviewDocument(_port()).create_server(docx_path, **kwargs)

    def __getattr__(self, name: str) -> Any:
        return getattr(self._inner, name)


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
