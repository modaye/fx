"""DWG/DXF 图纸服务：能力诊断与 VFS 到本地临时文件的适配。"""

from __future__ import annotations

from fx.services.cad.service import (
    CAD_MIME_TYPES,
    CAD_SUFFIX_SET,
    CAD_SUFFIXES,
    CadAvailability,
    CadDocumentLoader,
    canvas_available,
    create_cad_canvas,
    diagnose,
    harden_canvas_chrome,
    is_available,
    release_cad_canvas,
)

__all__ = [
    "CAD_MIME_TYPES",
    "CAD_SUFFIX_SET",
    "CAD_SUFFIXES",
    "CadAvailability",
    "CadDocumentLoader",
    "canvas_available",
    "create_cad_canvas",
    "diagnose",
    "harden_canvas_chrome",
    "is_available",
    "release_cad_canvas",
]
