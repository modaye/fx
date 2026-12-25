"""CAD Feature 装配。"""

from __future__ import annotations

from fx.features.cad.application.ports.cad import CadDocumentPort
from fx.features.composition import PortContainer


def wire(container: PortContainer) -> None:
    """绑定默认 CAD Adapter。"""
    from fx.features.cad.infrastructure.adapter import CadDocumentAdapter

    container.bind(CadDocumentPort, CadDocumentAdapter())


def _wire(container: PortContainer) -> None:
    wire(container)


CONTAINER = PortContainer(_wire)


def cad_port() -> CadDocumentPort:
    """返回已装配的 CAD Port。"""
    return CONTAINER.get(CadDocumentPort)
