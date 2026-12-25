"""CAD Port 的基础设施 Adapter。"""

from __future__ import annotations

from typing import Any

from fx.core.vfs.service import VirtualFsService
from fx.features.cad.infrastructure.service import (
    CadDocumentLoader,
    cad_bytes_digest,
    drop_cached_cad_document,
    is_available,
    remember_cad_document,
    take_cached_cad_document,
)


class CadDocumentAdapter:
    """把现有 CAD 基础设施接到 :class:`CadDocumentPort`。"""

    def is_available(self) -> bool:
        return is_available()

    def create_loader(self, vfs: VirtualFsService) -> Any:
        return CadDocumentLoader(vfs)

    def bytes_digest(self, data: bytes) -> str:
        return cad_bytes_digest(data)

    def take_cached(self, digest: str) -> object | None:
        return take_cached_cad_document(digest)

    def remember(self, digest: str, document: object) -> None:
        remember_cad_document(digest, document)

    def drop_cached(self, digest: str) -> None:
        drop_cached_cad_document(digest)

    def materialize(self, loader: Any, node_id: str, filename: str) -> Any:
        return loader.materialize(node_id, filename)
