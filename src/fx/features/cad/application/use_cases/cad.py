"""CAD 加载图纸与缓存文档用例。"""

from __future__ import annotations

from typing import Any

from fx.core.vfs.service import VirtualFsService
from fx.features.cad.application.ports.cad import CadDocumentPort


class LoadCadDocument:
    """创建图纸加载器，并查询 CAD 能力是否可用。"""

    def __init__(self, port: CadDocumentPort) -> None:
        self._port = port

    def available(self) -> bool:
        return self._port.is_available()

    def create_loader(self, vfs: VirtualFsService) -> Any:
        return self._port.create_loader(vfs)

    def digest(self, data: bytes) -> str:
        return self._port.bytes_digest(data)


class CacheCadDocument:
    """页签关闭后记住未改动图纸，改写前丢掉缓存。"""

    def __init__(self, port: CadDocumentPort) -> None:
        self._port = port

    def take(self, digest: str) -> object | None:
        return self._port.take_cached(digest)

    def remember(self, digest: str, document: object) -> None:
        self._port.remember(digest, document)

    def drop(self, digest: str) -> None:
        self._port.drop_cached(digest)
