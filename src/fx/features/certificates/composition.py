"""证件 Feature 装配。"""

from __future__ import annotations

from fx.features.certificates.application.ports.certificates import (
    CertificateResultPort,
    CertificateScopePort,
    LocalFolderPort,
)
from fx.features.composition import PortContainer


def wire(container: PortContainer) -> None:
    """绑定默认证件 Adapter。"""
    from fx.features.certificates.infrastructure.adapters import (
        CertificateResultAdapter,
        LocalFolderAdapter,
        ReferenceDirectoryScopeAdapter,
    )

    container.bind(CertificateScopePort, ReferenceDirectoryScopeAdapter())
    container.bind(CertificateResultPort, CertificateResultAdapter())
    container.bind(LocalFolderPort, LocalFolderAdapter())


def _wire(container: PortContainer) -> None:
    wire(container)


CONTAINER = PortContainer(_wire)


def scope_port() -> CertificateScopePort:
    """返回扫描范围 Port。"""
    return CONTAINER.get(CertificateScopePort)


def result_port() -> CertificateResultPort:
    """返回结果落盘 Port。"""
    return CONTAINER.get(CertificateResultPort)


def local_folder_port() -> LocalFolderPort:
    """返回本机目录 Port。"""
    return CONTAINER.get(LocalFolderPort)
