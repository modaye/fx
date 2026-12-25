"""文档操作 Feature 装配。"""

from __future__ import annotations

from fx.features.composition import PortContainer
from fx.features.document_ops.application.ports.document_ops import DocumentOpsPort, DocumentScopePort


def wire(container: PortContainer) -> None:
    """绑定默认文档操作 Adapter。"""
    from fx.features.document_ops.infrastructure.adapter import DocumentOpsAdapter, DocumentScopeAdapter

    scope = DocumentScopeAdapter()
    container.bind(DocumentScopePort, scope)
    container.bind(DocumentOpsPort, DocumentOpsAdapter(scope))


def _wire(container: PortContainer) -> None:
    wire(container)


CONTAINER = PortContainer(_wire)


def document_ops_port() -> DocumentOpsPort:
    """返回文档操作 Port。"""
    return CONTAINER.get(DocumentOpsPort)


def document_scope_port() -> DocumentScopePort:
    """返回文档校验范围 Port。"""
    return CONTAINER.get(DocumentScopePort)
