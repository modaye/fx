"""兼容出口：投影与相机已迁到 Domain。"""

from fx.features.map.domain.projection import *  # noqa: F403
from fx.features.map.domain.projection import (  # noqa: F401
    _tile_lonlat_range,
    __all__ as __all__,
)
