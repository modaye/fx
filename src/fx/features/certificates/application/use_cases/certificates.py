"""证件扫描、信息提取与本机目录处理用例。"""

from __future__ import annotations

from collections.abc import Callable
from datetime import date
from pathlib import Path
from typing import Any

from fx.core.vfs.service import VirtualFsService
from fx.features.certificates.application.ports.certificates import LocalFolderPort


class ScanCertificates:
    """对工作区子树做证件有效期扫描。"""

    def execute(self, vfs: VirtualFsService, folder_id: str, rule_set: Any, **kwargs: Any) -> Any:
        from fx.features.certificates.application.scan import run_cert_scan

        return run_cert_scan(vfs, folder_id, rule_set, **kwargs)


class ExtractCertificateInfo:
    """对工作区子树提取证件字段。"""

    def execute(self, vfs: VirtualFsService, folder_id: str, **kwargs: Any) -> Any:
        from fx.features.certificates.application.info_extract import run_cert_info_extract

        return run_cert_info_extract(vfs, folder_id, **kwargs)


class ScanLocalFolder:
    """对本机文件夹做有效期扫描。"""

    def __init__(self, port: LocalFolderPort) -> None:
        self._port = port

    def execute(
        self,
        folder: Path,
        rule_set: Any,
        *,
        ocr: Callable[[bytes], list[dict]],
        today: date | None = None,
        **kwargs: Any,
    ) -> Any:
        return self._port.scan_local_folder(folder, rule_set, ocr=ocr, today=today, **kwargs)


class ExtractLocalFolder:
    """对本机文件夹提取证件信息。"""

    def __init__(self, port: LocalFolderPort) -> None:
        self._port = port

    def execute(
        self,
        folder: Path,
        *,
        ocr: Callable[[bytes], list[dict]],
        profiles: Any,
        **kwargs: Any,
    ) -> Any:
        return self._port.extract_local_folder(folder, ocr=ocr, profiles=profiles, **kwargs)
