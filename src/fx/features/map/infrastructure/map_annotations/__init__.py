"""地图标注：用户在图上添加的符号与文本框。

与 :mod:`fx.features.map.infrastructure.ovital` 并列：那个管地图**内容**，这个管用户在图上**加的东西**。
内容写回要保持原样，标注是我们自己定义的结构，两者混在一层会互相牵制。

标注存在 KML 里一个叫「施工标注」的文件夹内，用 ``ExtendedData`` 承载属性，
因此换了机器、用奥维打开、上传到别处，标注还能读回来。
"""

from __future__ import annotations

from fx.features.map.infrastructure.map_annotations.kml_store import (
    ANNOTATION_FOLDER_NAME,
    merge_annotations_into_kml,
    read_annotations_from_kml,
)
from fx.features.map.domain.geodesy import format_distance_m, haversine_m, path_length_m
from fx.features.map.infrastructure.map_annotations.model import (
    AnchorCorner,
    AnnotationDocument,
    LineAnnotation,
    NorthArrowSpec,
    PinAnnotation,
    SymbolDefinition,
    TextBoxAnnotation,
    new_annotation_id,
)

__all__ = [
    "ANNOTATION_FOLDER_NAME",
    "BUILTIN_ICONS",
    "AnchorCorner",
    "AnnotationDocument",
    "LineAnnotation",
    "NorthArrowSpec",
    "PinAnnotation",
    "SymbolDefinition",
    "SymbolLibrary",
    "TextBoxAnnotation",
    "builtin_symbols",
    "default_symbol_library",
    "format_distance_m",
    "haversine_m",
    "merge_annotations_into_kml",
    "new_annotation_id",
    "path_length_m",
    "read_annotations_from_kml",
]

_SYMBOL_EXPORTS = frozenset(
    {
        "BUILTIN_ICONS",
        "SymbolLibrary",
        "builtin_symbols",
        "default_symbol_library",
    }
)


def __getattr__(name: str):
    """符号库属于 Drawing。按需转出，避免标注包初始化时加载 Qt。"""
    if name in _SYMBOL_EXPORTS:
        from fx.features.map.drawing import symbols

        return getattr(symbols, name)
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
