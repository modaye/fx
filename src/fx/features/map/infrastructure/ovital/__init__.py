"""奥维地图读取入口。

对齐 DWG 预览的分层：服务层声明后缀并完成解析，页签和后台线程不自己认文件格式。
与 DWG 不同的是，这里没有第三方画布库，解析结果是内存中的 :class:`MapDocument`，
不需要先把节点落成临时文件。
"""

from __future__ import annotations

from fx.features.map.infrastructure.ovital.errors import (
    OvitalDecodeError,
    OvitalFormatError,
    OvitalMapError,
)
from fx.features.map.infrastructure.ovital.model import (
    FeatureStyle,
    GeometryKind,
    MapDocument,
    MapFeature,
    MapPart,
    SourceCrs,
)
from fx.features.map.infrastructure.ovital.reader import (
    OVITAL_MIME_TYPES,
    OVITAL_SUFFIX_SET,
    OVITAL_SUFFIXES,
    read_ovital_bytes,
)

__all__ = [
    "OVITAL_MIME_TYPES",
    "OVITAL_SUFFIXES",
    "OVITAL_SUFFIX_SET",
    "FeatureStyle",
    "GeometryKind",
    "MapDocument",
    "MapFeature",
    "MapPart",
    "OvitalDecodeError",
    "OvitalFormatError",
    "OvitalMapError",
    "SourceCrs",
    "read_ovital_bytes",
]
