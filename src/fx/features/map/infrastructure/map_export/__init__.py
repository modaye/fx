"""地图渲染图导出：区域内的项目要素 + 附近河流道路村庄。

与预览页签的分工：

* 预览页签负责"看一眼对不对"，交互式、异步、只在屏幕上。
* 本子包负责"出一张图发给别人"，一次性、同步、写到磁盘。

数据获取（Overpass）与图片绘制（QPainter）分在两个模块，这样可以单独测试
解析逻辑，不必联网也不必起 Qt 事件循环。

渲染器已迁到 drawing。本包在加载 ``tile_fetcher`` 时不能再回头导入渲染器，
否则会和 drawing 形成循环导入。``ExportOptions`` 等符号按需转出。
"""

from __future__ import annotations

from typing import Any

from fx.features.map.infrastructure.map_export.tile_fetcher import (
    TileFetcher,
    TileFetchError,
    covering_tile_keys,
    tile_pixel_rect,
)

_RENDERER_EXPORTS = frozenset(
    {
        "ExportOptions",
        "ExportResult",
        "ImageFormat",
        "render_map_image",
    }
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


def __getattr__(name: str) -> Any:
    """按需转出已迁到 drawing 的渲染符号，避开包初始化循环。"""
    if name in _RENDERER_EXPORTS:
        from fx.features.map.infrastructure.map_export import renderer

        return getattr(renderer, name)
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
