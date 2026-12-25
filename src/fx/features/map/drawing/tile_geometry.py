"""瓦片四角的世界坐标。预览与导出共用，避免服务层反向依赖界面控件。"""

from __future__ import annotations

from fx.features.map.drawing.tile_sources import TileGrid
from fx.features.map.infrastructure.ovital.projection import (
    gcj02_mercator_to_wgs84_mercator,
    tile_mercator_bounds,
)


def tile_world_quad(
    tx: int,
    ty: int,
    zoom: int,
    grid: TileGrid = TileGrid.WGS84,
) -> tuple[tuple[float, float], ...]:
    """瓦片四角在世界坐标（WGS84 墨卡托米）中的位置。"""
    west, south, east, north = tile_mercator_bounds(tx, ty, zoom)
    corners = ((west, north), (east, north), (east, south), (west, south))
    if not grid.needs_correction:
        return corners
    xs = [corner[0] for corner in corners]
    ys = [corner[1] for corner in corners]
    fixed_x, fixed_y = gcj02_mercator_to_wgs84_mercator(xs, ys)
    return tuple((float(x), float(y)) for x, y in zip(fixed_x, fixed_y, strict=True))
