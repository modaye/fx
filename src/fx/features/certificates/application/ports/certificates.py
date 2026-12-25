"""证件扫描范围、结果落盘与本机目录处理端口。"""

from __future__ import annotations

from collections.abc import Callable
from datetime import date
from pathlib import Path
from typing import Any, Protocol

from fx.core.vfs.service import VirtualFsService


class CertificateScopePort(Protocol):
    """列出某个文件夹应对内容扫描的节点，并给出操作停止点。"""

    def content_node_ids(self, vfs: VirtualFsService, folder_id: str) -> frozenset[str]: ...

    def operation_stop_id(self, vfs: VirtualFsService, folder_id: str) -> str: ...


class CertificateResultPort(Protocol):
    """证件结果文件夹与 Excel 列宽选项。"""

    def result_folder_name(self) -> str: ...

    def ensure_result_folder(self, vfs: VirtualFsService, scanned_folder_id: str) -> tuple[str, str]: ...

    def node_is_inside_result_folder(
        self,
        vfs: VirtualFsService,
        node_id: str,
        *,
        stop_at: str,
    ) -> bool: ...

    def scan_fit_columns(self) -> bool: ...

    def extract_fit_columns(self) -> bool: ...


class LocalFolderPort(Protocol):
    """本机文件夹证件扫描与信息提取。"""

    def scan_local_folder(
        self,
        folder: Path,
        rule_set: Any,
        *,
        ocr: Callable[[bytes], list[dict]],
        today: date | None = None,
        **kwargs: Any,
    ) -> Any: ...

    def extract_local_folder(
        self,
        folder: Path,
        *,
        ocr: Callable[[bytes], list[dict]],
        profiles: Any,
        **kwargs: Any,
    ) -> Any: ...
