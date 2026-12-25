"""地图 Application API。

出图用例从这里进入。界面和 Worker 不直接依赖渲染基础设施。
"""

from fx.features.map.infrastructure.map_context import ContextBundle, fetch_context
from fx.features.map.infrastructure.map_export import (
    ExportOptions,
    ExportResult,
    ImageFormat,
    render_map_image,
)
from fx.features.map.infrastructure.map_annotations.sidecar import load_annotations_for_map
from fx.features.map.infrastructure.ovital import OvitalMapError, read_ovital_bytes

__all__ = [
    "ContextBundle",
    "ExportOptions",
    "ExportResult",
    "ImageFormat",
    "OvitalMapError",
    "fetch_context",
    "load_annotations_for_map",
    "read_ovital_bytes",
    "render_map_image",
]
