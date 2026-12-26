"""导出用的同步瓦片获取。

预览画布用 ``QNetworkAccessManager`` 异步取瓦片，因为拖动时不能让界面卡住。
导出只有一次、结果要立刻拿到，同步取更简单，也不必把事件循环拖进导出流程。

三级缓存，和预览共用同一套磁盘目录：
内存（单次导出内复用）→ 磁盘（跨次导出复用）→ 网络。
"""

from __future__ import annotations

import urllib.error
import urllib.request
from collections.abc import Callable, Iterable
from pathlib import Path

from loguru import logger
from PySide6.QtGui import QImage

from fx.paths import get_app_data_dir
from fx.features.map.domain.projection import tile_mercator_bounds
from fx.features.map.drawing.tile_sources import TileSource, format_tile_url, redact_tile_url

__all__ = [
    "TileFetchError",
    "TileFetcher",
    "covering_tile_keys",
    "tile_pixel_rect",
]

_USER_AGENT = "fx-map-export/1.0"
_DOWNLOAD_TIMEOUT_S = 20.0


class TileFetchError(RuntimeError):
    """一张瓦片都没取到。整张导出图会缺少底图，调用方需要提示用户。"""


def covering_tile_keys(
    bounds: tuple[float, float, float, float],
    zoom: int,
    *,
    limit: int = 400,
    gcj_grid: bool = False,
) -> list[tuple[int, int, int]]:
    """
    覆盖一块墨卡托范围的瓦片编号。

    与预览用的 :func:`~fx.features.map.infrastructure.ovital.projection.covering_tiles` 不同，
    导出不能"只留视口中心附近"——那样会出现空角。因此这里超过 ``limit``
    直接报错，让调用方降低级别或缩小范围，而不是悄悄裁掉一块。

    参数:
        bounds: ``(west, south, east, north)``，Web 墨卡托米。
        zoom: 级别。
        limit: 允许的最大张数。400 张约等于 4 MB 下载量。

    返回:
        ``(z, x, y)`` 列表，按行优先顺序。

    异常:
        ValueError: 需要的瓦片数超过 ``limit``。
    """
    import mercantile

    west, south, east, north = bounds
    if east < west or north < south:
        raise ValueError(f"包围盒方向错误: {bounds}")

    from fx.features.map.domain.projection import _tile_lonlat_range

    ranged = _tile_lonlat_range((west, south, east, north), gcj_grid=gcj_grid)
    if ranged is None:
        return []
    lon_min, lat_min, lon_max, lat_max = ranged

    upper_left = mercantile.tile(lon_min, lat_max, zoom)
    lower_right = mercantile.tile(lon_max, lat_min, zoom)
    max_index = (1 << zoom) - 1
    x0 = min(max(min(upper_left.x, lower_right.x), 0), max_index)
    x1 = min(max(max(upper_left.x, lower_right.x), 0), max_index)
    y0 = min(max(min(upper_left.y, lower_right.y), 0), max_index)
    y1 = min(max(max(upper_left.y, lower_right.y), 0), max_index)

    count = (x1 - x0 + 1) * (y1 - y0 + 1)
    if count > limit:
        raise ValueError(f"z{zoom} 需要 {count} 张瓦片，超过上限 {limit}。请降低级别或缩小导出范围。")
    return [(zoom, tx, ty) for ty in range(y0, y1 + 1) for tx in range(x0, x1 + 1)]


def tile_pixel_rect(
    tx: int,
    ty: int,
    zoom: int,
    bounds: tuple[float, float, float, float],
    size: tuple[int, int],
) -> tuple[float, float, float, float]:
    """
    瓦片在导出图中的像素范围 ``(left, top, width, height)``。

    WGS84 网格的瓦片是轴对齐矩形，直接按世界坐标到像素的线性映射算即可。

    参数:
        tx: 瓦片列号。
        ty: 瓦片行号。
        zoom: 级别。
        bounds: 导出范围的墨卡托 ``(west, south, east, north)``。
        size: 导出图尺寸 ``(宽, 高)``。

    返回:
        ``(left, top, width, height)``，单位是导出图像素，可能超出画布。

    异常:
        ValueError: 导出范围宽或高为 0。
    """
    west, south, east, north = bounds
    span_x = east - west
    span_y = north - south
    if span_x <= 0 or span_y <= 0:
        raise ValueError(f"导出范围退化: {bounds}")

    width, height = size
    tile_west, tile_south, tile_east, tile_north = tile_mercator_bounds(tx, ty, zoom)
    left = (tile_west - west) / span_x * width
    top = (north - tile_north) / span_y * height
    tile_width = (tile_east - tile_west) / span_x * width
    tile_height = (tile_north - tile_south) / span_y * height
    return left, top, tile_width, tile_height


class TileFetcher:
    """
    同步瓦片获取器。

    同一个实例在多次 ``load`` 之间复用内存缓存，适合一次导出里反复取同一批瓦片
    （比如先铺影像、再叠注记时两个源各取一遍不重叠的部分）。
    """

    def __init__(
        self,
        source: TileSource,
        *,
        cache_root: Path | None = None,
        allow_network: bool = True,
    ) -> None:
        """
        参数:
            source: 数据源描述。
            cache_root: 缓存根目录。默认 ``<应用数据>/map-tiles/<源>/``。
            allow_network: 是否允许联网。置 ``False`` 时只用已有磁盘缓存，
                离线和测试场景用。
        """
        self._source = source
        self._cache_root = cache_root if cache_root is not None else (
            get_app_data_dir() / "map-tiles" / source.cache_folder
        )
        self._allow_network = allow_network
        self._memory: dict[tuple[int, int, int], QImage] = {}
        self._failed: set[tuple[int, int, int]] = set()

    @property
    def source(self) -> TileSource:
        """数据源描述。"""
        return self._source

    def _cache_path(self, key: tuple[int, int, int]) -> Path:
        zoom, tx, ty = key
        return self._cache_root / str(zoom) / str(tx) / f"{ty}.png"

    def load(
        self,
        keys: Iterable[tuple[int, int, int]],
        *,
        should_stop: Callable[[], bool] | None = None,
        on_progress: Callable[[str], None] | None = None,
    ) -> dict[tuple[int, int, int], QImage]:
        """
        取一批瓦片。

        失败的单张只记日志、不抛异常：导出图上缺一格总比整张图出不来好。
        全部失败时由调用方通过 :meth:`missing_all` 判断并提示。

        参数:
            keys: ``(z, x, y)`` 序列。

        返回:
            成功取到的瓦片，键与入参一致。
        """
        wanted = list(dict.fromkeys(keys))
        loaded: dict[tuple[int, int, int], QImage] = {}
        total = len(wanted)
        if on_progress is not None and total:
            on_progress(f"正在准备底图瓦片，共 {total} 张…")
        for index, key in enumerate(wanted, start=1):
            if should_stop is not None and should_stop():
                break
            cached = self._memory.get(key)
            if cached is not None:
                loaded[key] = cached
            else:
                image = self._load_one(key)
                if image is not None:
                    loaded[key] = image
            if on_progress is not None and (index == total or index == 1 or index % 4 == 0):
                on_progress(f"正在准备底图瓦片 {index}/{total}…")
        return loaded

    def missing_all(self, keys: Iterable[tuple[int, int, int]]) -> bool:
        """这批瓦片一张都没取到。用于提示"底图不可用"。"""
        return all(key in self._failed for key in keys)

    def _load_one(self, key: tuple[int, int, int]) -> QImage | None:
        path = self._cache_path(key)
        if path.is_file():
            image = QImage(str(path))
            if not image.isNull():
                self._memory[key] = image
                return image
        if not self._allow_network:
            self._failed.add(key)
            return None
        raw = self._download(key)
        if raw is None:
            self._failed.add(key)
            return None
        image = QImage()
        if not image.loadFromData(raw):
            logger.warning("瓦片解码失败 z{}/{}/{}", *key)
            self._failed.add(key)
            return None
        self._memory[key] = image
        self._write_disk(path, image)
        return image

    def _download(self, key: tuple[int, int, int]) -> bytes | None:
        zoom, tx, ty = key
        url = format_tile_url(self._source, zoom, tx, ty)
        request = urllib.request.Request(url, headers={"User-Agent": _USER_AGENT})
        try:
            with urllib.request.urlopen(request, timeout=_DOWNLOAD_TIMEOUT_S) as response:
                return response.read()
        except urllib.error.URLError as exc:
            logger.warning("瓦片下载失败 z{}/{}/{}: {}", zoom, tx, ty, redact_tile_url(str(exc)))
            return None
        except OSError as exc:
            logger.warning("瓦片下载异常 z{}/{}/{}: {}", zoom, tx, ty, redact_tile_url(str(exc)))
            return None

    def _write_disk(self, path: Path, image: QImage) -> None:
        try:
            path.parent.mkdir(parents=True, exist_ok=True)
            image.save(str(path), "PNG")
        except OSError as exc:
            logger.warning("瓦片缓存写入失败 {}: {}", path, exc)
