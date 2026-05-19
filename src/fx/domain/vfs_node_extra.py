"""虚拟节点 ``extra`` JSON 中与 UI 展示相关的约定键。"""

from __future__ import annotations

# Word 完整性（由「校验 Word 文档」写入；正常文件可为 ``ok`` 或缺省）
FX_DOCX_INTEGRITY_KEY = "fx_docx_integrity"
DOCX_INTEGRITY_OK = "ok"
DOCX_INTEGRITY_CORRUPT = "corrupt"

__all__ = [
    "DOCX_INTEGRITY_CORRUPT",
    "DOCX_INTEGRITY_OK",
    "FX_DOCX_INTEGRITY_KEY",
]
