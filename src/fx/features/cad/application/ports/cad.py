"""CAD 图纸加载与文档缓存端口。"""

from __future__ import annotations

from pathlib import Path
from typing import Any, Protocol

from fx.core.vfs.service import VirtualFsService


class CadDocumentPort(Protocol):
    """把 VFS 图纸落到临时文件，并缓存未改动的解析结果。"""

    def is_available(self) -> bool: ...

    def create_loader(self, vfs: VirtualFsService) -> Any: ...

    def bytes_digest(self, data: bytes) -> str: ...

    def take_cached(self, digest: str) -> object | None: ...

    def remember(self, digest: str, document: object) -> None: ...

    def drop_cached(self, digest: str) -> None: ...

    def materialize(self, loader: Any, node_id: str, filename: str) -> Path: ...
