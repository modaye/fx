"""CAD Application API。

界面通过这里加载图纸、缓存文档。画布创建留在 Presentation。
"""

from __future__ import annotations

from typing import Any

from fx.core.vfs.service import VirtualFsService
from fx.features.cad.application.ports.cad import CadDocumentPort
from fx.features.cad.application.use_cases.cad import CacheCadDocument, LoadCadDocument

CAD_SUFFIX_SET = frozenset({".dwg", ".dxf"})
CAD_MIME_TYPES = frozenset(
    {
        "image/vnd.dwg",
        "image/vnd.dxf",
        "application/acad",
        "application/x-acad",
        "application/dwg",
        "application/dxf",
    }
)


def _port() -> CadDocumentPort:
    from fx.features.cad.composition import cad_port

    return cad_port()


def is_available() -> bool:
    """CAD 预览能力是否可用。"""
    return LoadCadDocument(_port()).available()


def cad_bytes_digest(data: bytes) -> str:
    """图纸字节的内容摘要。"""
    return LoadCadDocument(_port()).digest(data)


def take_cached_cad_document(digest: str) -> object | None:
    """取出上次关掉时留下的未改动图纸。"""
    return CacheCadDocument(_port()).take(digest)


def remember_cad_document(digest: str, document: object) -> None:
    """页签关闭且图纸没改过时留下解析结果。"""
    CacheCadDocument(_port()).remember(digest, document)


def drop_cached_cad_document(digest: str) -> None:
    """图纸已改写或即将被改写时丢掉缓存。"""
    CacheCadDocument(_port()).drop(digest)


class CadDocumentLoader:
    """Application 侧加载器门面，内部委托给 Port 创建的实现。"""

    def __init__(self, vfs: VirtualFsService) -> None:
        self._inner = LoadCadDocument(_port()).create_loader(vfs)

    def materialize(self, node_id: str, filename: str) -> Any:
        """读出节点字节并写成临时文件。"""
        return self._inner.materialize(node_id, filename)

    def materialize_bytes(self, node_id: str, filename: str, data: bytes) -> Any:
        """把已经读出的字节写成临时文件。"""
        return self._inner.materialize_bytes(node_id, filename, data)

    def release(self, node_id: str) -> None:
        """删除某个节点对应的临时文件。"""
        self._inner.release(node_id)

    def release_all(self) -> None:
        """删除全部临时文件。"""
        self._inner.release_all()

    @property
    def cached_node_ids(self) -> tuple[str, ...]:
        """当前持有临时副本的节点 id。"""
        return self._inner.cached_node_ids

    @property
    def cached_temp_paths(self) -> tuple[Any, ...]:
        """当前持有的临时文件路径。"""
        return tuple(self._inner.cached_temp_paths)


__all__ = [
    "CAD_MIME_TYPES",
    "CAD_SUFFIX_SET",
    "CadDocumentLoader",
    "cad_bytes_digest",
    "drop_cached_cad_document",
    "is_available",
    "remember_cad_document",
    "take_cached_cad_document",
]
