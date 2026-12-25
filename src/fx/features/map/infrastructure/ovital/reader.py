"""按扩展名或文件头读取奥维地图。

页签和后台线程只调用 :func:`read_ovital_bytes`。
``.ovkml`` / ``.kml`` 走 KML 解析；``.ovobj`` 走对象读取
（``pyovobj`` + 自研扫描择优）。三者都落到同一个 :class:`MapDocument`，
预览与框选导出共用这一份。
"""

from __future__ import annotations

from collections.abc import Callable
from pathlib import Path

from fx.features.map.infrastructure.ovital.errors import OvitalFormatError
from fx.features.map.infrastructure.ovital.model import MapDocument
from fx.features.map.infrastructure.ovital.ovkml import read_ovkml_bytes
from fx.features.map.infrastructure.ovital.ovobj import read_ovobj_bytes

__all__ = [
    "OVITAL_MIME_TYPES",
    "OVITAL_SUFFIX_SET",
    "OVITAL_SUFFIXES",
    "read_ovital_bytes",
]

#: 双击后走内置预览的扩展名。``.kml`` 与奥维导出的 ``.ovkml`` 是同一类 XML。
OVITAL_SUFFIXES: tuple[str, ...] = (".ovkml", ".kml", ".ovobj")

#: 文件树与页签匹配用的扩展名集合。
OVITAL_SUFFIX_SET = frozenset(OVITAL_SUFFIXES)

#: 导入来源不一致时可能带上的 MIME。扩展名仍是主要判据。
OVITAL_MIME_TYPES = frozenset(
    {
        "application/vnd.google-earth.kml+xml",
        "application/vnd.ovital.ovkml",
        "application/vnd.ovital.ovobj",
    }
)

_OVOBJ_MAGIC = b"OviO"


def read_ovital_bytes(
    data: bytes,
    *,
    filename: str,
    should_stop: Callable[[], bool] | None = None,
) -> MapDocument:
    """
    读取一份奥维地图字节。

    文件头是 ``OviO`` 时按对象文件读，否则按 KML 读。
    扩展名和内容对不上时以内容为准，避免把 KML 误当成对象文件。
    """
    payload = data[3:] if data.startswith(b"\xef\xbb\xbf") else data
    stripped = payload.lstrip()
    suffix = Path(filename).suffix.lower()
    if stripped.startswith(_OVOBJ_MAGIC):
        return read_ovobj_bytes(data, name=filename, should_stop=should_stop)
    if suffix in {".ovkml", ".kml"} or stripped.startswith((b"<", b"<?xml")):
        return read_ovkml_bytes(data, name=filename)
    if suffix == ".ovobj":
        return read_ovobj_bytes(data, name=filename, should_stop=should_stop)
    raise OvitalFormatError("无法识别的奥维地图文件。支持 .ovkml、.kml 和 .ovobj。")
