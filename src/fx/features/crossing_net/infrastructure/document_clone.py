"""CAD 文档深拷贝：经临时文件 save/open，避免改坏初始图会话。"""

from __future__ import annotations

from pathlib import Path
from tempfile import TemporaryDirectory

from loguru import logger

_LOG = "[crossing-net]"


def clone_cad_document(document: object, *, suffix: str = ".dxf") -> object:
    """复制一份独立的 ``CadDocument``。

    Args:
        document: 已打开的 cadcore 文档。
        suffix: 临时文件后缀；``.dxf`` 往返更稳，``.dwg`` 也可。

    Returns:
        新文档实例，与原文档互不影响。
    """
    import cadcore

    ext = suffix if suffix.startswith(".") else f".{suffix}"
    with TemporaryDirectory(prefix="fx_crossing_clone_") as tmp:
        path = Path(tmp) / f"clone{ext}"
        document.save(str(path))  # type: ignore[attr-defined]
        cloned = cadcore.CadDocument.open(str(path))
    logger.debug("{} 已克隆 CAD 文档 → {}", _LOG, ext)
    return cloned


__all__ = ["clone_cad_document"]
