"""文档转换、合并、完整性检查与比对用例。"""

from __future__ import annotations

from pathlib import Path
from typing import Any

from fx.core.vfs.service import VirtualFsService
from fx.features.document_ops.application.ports.document_ops import DocumentOpsPort


class ConvertOffice:
    """把 Office 文件转为 PDF。"""

    def __init__(self, port: DocumentOpsPort) -> None:
        self._port = port

    def execute(self, source_path: Path, pdf_path: Path, **kwargs: Any) -> Path:
        return self._port.convert_office_to_pdf(source_path, pdf_path, **kwargs)

    def is_excel(self, path: Path | str) -> bool:
        return self._port.is_excel_pdf_source(path)

    def recover_abort(self) -> None:
        self._port.recover_after_docx_to_pdf_worker_abort()


class MergeDocuments:
    """合并 Word 或 PDF。"""

    def __init__(self, port: DocumentOpsPort) -> None:
        self._port = port

    def merge_docx(self, source_paths: list[Path], output_path: Path, **kwargs: Any) -> Path:
        return self._port.merge_docx_files(source_paths, output_path, **kwargs)

    def merge_pdf(self, source_paths: list[Path], output_path: Path, **kwargs: Any) -> Path:
        return self._port.merge_pdf_files(source_paths, output_path, **kwargs)


class CheckDocxIntegrity:
    """收集并检查子树中的 Word 文件。"""

    def __init__(self, port: DocumentOpsPort) -> None:
        self._port = port

    def collect(self, vfs: VirtualFsService, folder_id: str) -> list[Any]:
        return self._port.collect_docx_files(vfs, folder_id)

    def healthy(self, data: bytes) -> bool:
        return self._port.is_docx_bytes_healthy(data)


class CompareDocuments:
    """比较两份 Word，并生成标记稿或嵌入预览。"""

    def __init__(self, port: DocumentOpsPort) -> None:
        self._port = port

    def ensure_available(self) -> None:
        self._port.ensure_word_diff_available()

    def compare(self, left: Path, right: Path) -> Any:
        return self._port.compare_docx_paths(left, right)

    def export_marked(self, left: Path, right: Path, output: Path) -> int:
        return self._port.export_marked_docx(left, right, output)

    def preview(self, left: Path, right: Path) -> Any:
        return self._port.build_embedded_preview(left, right)

    def format_changes(self, result: Any) -> str:
        return self._port.format_change_list(result)


class PreviewDocument:
    """启动 Word 预览资源服务。"""

    def __init__(self, port: DocumentOpsPort) -> None:
        self._port = port

    def create_server(self, docx_path: Path, **kwargs: Any) -> Any:
        return self._port.create_preview_server(docx_path, **kwargs)
