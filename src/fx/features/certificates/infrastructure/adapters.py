"""证件 Port 的 Adapter。

``ReferenceDirectoryScopeAdapter`` 过渡期仍调用 ``fx.services.reference_directory``，
完整 services 迁移留给后续任务。
"""

from __future__ import annotations

from collections.abc import Callable
from datetime import date
from pathlib import Path
from typing import Any

from fx.core.vfs.service import VirtualFsService
from fx.features.certificates.infrastructure.export_options import (
    cert_extract_fit_columns,
    cert_scan_fit_columns,
)
from fx.features.certificates.infrastructure.local_folder import extract_local_folder, scan_local_folder
from fx.features.certificates.infrastructure.result_folder import (
    RESULT_FOLDER_NAME,
    ensure_result_folder,
    node_is_inside_result_folder,
)


class ReferenceDirectoryScopeAdapter:
    """用引用目录服务列出扫描范围内的内容节点。"""

    def content_node_ids(self, vfs: VirtualFsService, folder_id: str) -> frozenset[str]:
        from fx.services.reference_directory import ReferenceDirectoryService

        return ReferenceDirectoryService(vfs).content_node_ids(folder_id)

    def operation_stop_id(self, vfs: VirtualFsService, folder_id: str) -> str:
        from fx.services.reference_directory import ReferenceDirectoryService

        return ReferenceDirectoryService(vfs).operation_stop_id(folder_id)


class CertificateResultAdapter:
    """结果文件夹与导出列宽。"""

    def result_folder_name(self) -> str:
        return RESULT_FOLDER_NAME

    def ensure_result_folder(self, vfs: VirtualFsService, scanned_folder_id: str) -> tuple[str, str]:
        return ensure_result_folder(vfs, scanned_folder_id)

    def node_is_inside_result_folder(
        self,
        vfs: VirtualFsService,
        node_id: str,
        *,
        stop_at: str,
    ) -> bool:
        return node_is_inside_result_folder(vfs, node_id, stop_at=stop_at)

    def scan_fit_columns(self) -> bool:
        return cert_scan_fit_columns()

    def extract_fit_columns(self) -> bool:
        return cert_extract_fit_columns()


class LocalFolderAdapter:
    """本机目录扫描与信息提取。"""

    def scan_local_folder(
        self,
        folder: Path,
        rule_set: Any,
        *,
        ocr: Callable[[bytes], list[dict]],
        today: date | None = None,
        **kwargs: Any,
    ) -> Any:
        return scan_local_folder(folder, rule_set, ocr=ocr, today=today, **kwargs)

    def extract_local_folder(
        self,
        folder: Path,
        *,
        ocr: Callable[[bytes], list[dict]],
        profiles: Any,
        **kwargs: Any,
    ) -> Any:
        return extract_local_folder(folder, ocr=ocr, profiles=profiles, **kwargs)
