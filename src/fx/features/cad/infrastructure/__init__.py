"""DWG/DXF 图纸服务：能力诊断与 VFS 到本地临时文件的适配。"""

from __future__ import annotations

from fx.features.cad.infrastructure.service import (
    CAD_MIME_TYPES,
    CAD_SUFFIX_SET,
    CAD_SUFFIXES,
    CadAvailability,
    CadDocumentLoader,
    cad_bytes_digest,
    canvas_available,
    clear_cad_document_cache,
    create_cad_canvas,
    diagnose,
    drop_cached_cad_document,
    harden_canvas_chrome,
    is_available,
    release_cad_canvas,
    remember_cad_document,
    take_cached_cad_document,
)

__all__ = [
    "CAD_MIME_TYPES",
    "CAD_SUFFIX_SET",
    "CAD_SUFFIXES",
    "CadAvailability",
    "CadDocumentLoader",
    "cad_bytes_digest",
    "canvas_available",
    "clear_cad_document_cache",
    "create_cad_canvas",
    "diagnose",
    "drop_cached_cad_document",
    "harden_canvas_chrome",
    "is_available",
    "release_cad_canvas",
    "remember_cad_document",
    "take_cached_cad_document",
]
