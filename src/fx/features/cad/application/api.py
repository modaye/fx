"""CAD Application API。

界面和其他 Feature 通过这里加载图纸、创建画布，不直接导入 CAD 基础设施。
"""

from fx.features.cad.infrastructure.service import (
    CAD_MIME_TYPES,
    CAD_SUFFIX_SET,
    CadDocumentLoader,
    cad_bytes_digest,
    create_cad_canvas,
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
    "CadDocumentLoader",
    "cad_bytes_digest",
    "create_cad_canvas",
    "drop_cached_cad_document",
    "harden_canvas_chrome",
    "is_available",
    "release_cad_canvas",
    "remember_cad_document",
    "take_cached_cad_document",
]
