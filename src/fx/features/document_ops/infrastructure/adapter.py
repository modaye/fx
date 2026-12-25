"""文档操作 Port 的 Adapter。

``DocumentScopeAdapter`` 过渡期仍调用 ``fx.core.vfs.reference_directory``。
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

from fx.core.vfs.service import VirtualFsService
from fx.domain.dtos import NodeDTO
from fx.features.document_ops.application.ports.document_ops import DocumentScopePort
from fx.features.document_ops.infrastructure.document_ops import (
    convert_office_to_pdf,
    is_excel_pdf_source,
    merge_docx_files,
    merge_pdf_files,
    recover_after_docx_to_pdf_worker_abort,
)
from fx.features.document_ops.infrastructure.docx_integrity import is_docx_bytes_healthy
from fx.features.document_ops.infrastructure.docx_preview_http import DocxPreviewAssetServer
from fx.features.document_ops.infrastructure.word_compare import (
    build_embedded_preview,
    compare_docx_paths,
    ensure_word_diff_available,
    export_marked_docx,
    format_change_list,
)


class DocumentScopeAdapter:
    """用引用目录服务列出子树内容节点。"""

    def content_node_ids(self, vfs: VirtualFsService, folder_id: str) -> frozenset[str]:
        from fx.core.vfs.reference_directory import ReferenceDirectoryService

        return ReferenceDirectoryService(vfs).content_node_ids(folder_id)


class DocumentOpsAdapter:
    """把现有文档操作接到 Port。"""

    def __init__(self, scope: DocumentScopePort | None = None) -> None:
        self._scope = scope or DocumentScopeAdapter()

    def convert_office_to_pdf(self, source_path: Path, pdf_path: Path, **kwargs: Any) -> Path:
        return convert_office_to_pdf(source_path, pdf_path, **kwargs)

    def is_excel_pdf_source(self, path: Path | str) -> bool:
        return is_excel_pdf_source(path)

    def merge_docx_files(self, source_paths: list[Path], output_path: Path, **kwargs: Any) -> Path:
        return merge_docx_files(source_paths, output_path, **kwargs)

    def merge_pdf_files(self, source_paths: list[Path], output_path: Path, **kwargs: Any) -> Path:
        return merge_pdf_files(source_paths, output_path, **kwargs)

    def recover_after_docx_to_pdf_worker_abort(self) -> None:
        recover_after_docx_to_pdf_worker_abort()

    def collect_docx_files(self, vfs: VirtualFsService, folder_id: str) -> list[NodeDTO]:
        """按范围 Port 列出子树中的 Word 文件。"""
        out: list[NodeDTO] = []
        for nid in self._scope.content_node_ids(vfs, folder_id):
            node = vfs.get(nid)
            if node is None or not node.is_file:
                continue
            low = node.name.lower()
            if low.endswith(".docx") or low.endswith(".docm"):
                out.append(node)
        out.sort(key=lambda item: item.name.lower())
        return out

    def is_docx_bytes_healthy(self, data: bytes) -> bool:
        return is_docx_bytes_healthy(data)

    def ensure_word_diff_available(self) -> None:
        ensure_word_diff_available()

    def compare_docx_paths(self, left: Path, right: Path) -> Any:
        return compare_docx_paths(left, right)

    def export_marked_docx(self, left: Path, right: Path, output: Path) -> int:
        return export_marked_docx(left, right, output)

    def build_embedded_preview(self, left: Path, right: Path) -> Any:
        return build_embedded_preview(left, right)

    def format_change_list(self, result: Any) -> str:
        return format_change_list(result)

    def create_preview_server(self, docx_path: Path, **kwargs: Any) -> Any:
        return DocxPreviewAssetServer(docx_path, **kwargs)
