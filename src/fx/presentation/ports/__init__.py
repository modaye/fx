"""宿主能力 Port：Feature Presentation 通过这里注入壳层能力。"""

from fx.presentation.ports.host import (
    DocxIntegrityHost,
    ExternalEditHost,
    HostShell,
    ImportHost,
    StatusHost,
    TabAreaHost,
    TreeHost,
    WorkspaceHost,
)

__all__ = [
    "DocxIntegrityHost",
    "ExternalEditHost",
    "HostShell",
    "ImportHost",
    "StatusHost",
    "TabAreaHost",
    "TreeHost",
    "WorkspaceHost",
]
