"""区域上下文子包：导出渲染图时叠加的「附近有什么」。

两条取数路径：

* :mod:`fx.features.map.infrastructure.map_context.overpass` —— 在线查 Overpass API。
* :mod:`fx.features.map.infrastructure.map_context.offline` —— 读本地 OSM 数据，完全离线。

两者产出同一个 :class:`ContextBundle`，渲染器不必关心数据从哪来。
"""

from __future__ import annotations

from fx.features.map.infrastructure.map_context.model import (
    ContextBundle,
    ContextCategory,
    ContextFeature,
    category_spec,
)
from fx.features.map.infrastructure.map_context.offline import (
    LOCAL_ATTRIBUTION,
    SUPPORTED_SUFFIXES,
    build_index,
    load_offline_context,
    read_local_file,
)
from fx.features.map.infrastructure.map_context.overpass import (
    OSM_ATTRIBUTION,
    OverpassError,
    build_overpass_query,
    fetch_context,
    parse_overpass_payload,
)

__all__ = [
    "LOCAL_ATTRIBUTION",
    "OSM_ATTRIBUTION",
    "SUPPORTED_SUFFIXES",
    "ContextBundle",
    "ContextCategory",
    "ContextFeature",
    "OverpassError",
    "build_index",
    "build_overpass_query",
    "category_spec",
    "fetch_context",
    "load_offline_context",
    "parse_overpass_payload",
    "read_local_file",
]
