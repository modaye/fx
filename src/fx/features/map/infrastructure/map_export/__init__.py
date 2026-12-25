"""地图渲染图导出：区域内的项目要素 + 附近河流道路村庄。

与预览页签的分工：

* 预览页签负责"看一眼对不对"，交互式、异步、只在屏幕上。
* 本子包负责"出一张图发给别人"，一次性、同步、写到磁盘。

数据获取（Overpass）与图片绘制（QPainter）分在两个模块，这样可以单独测试
解析逻辑，不必联网也不必起 Qt 事件循环。
"""

from __future__ import annotations

from fx.features.map.infrastructure.map_export.renderer import (
    ExportOptions,
    ExportResult,
    ImageFormat,
    render_map_image,
)
from fx.features.map.infrastructure.map_export.tile_fetcher import (
    TileFetcher,
    TileFetchError,
    covering_tile_keys,
    tile_pixel_rect,
)

__all__ = [
    "ExportOptions",
    "ExportResult",
    "ImageFormat",
    "TileFetchError",
    "TileFetcher",
    "covering_tile_keys",
    "render_map_image",
    "tile_pixel_rect",
]
