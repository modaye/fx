"""XYZ 瓦片下载与贴图。

瓦片范围来自 ``mercantile``，和线路的 EPSG:3857 是同一套坐标。下载在 ``QNetworkAccessManager`` 里异步进行，
画布只贴已经在内存或磁盘里的图；拖动期间不发起新请求。

## 瓦片到屏幕的变换

对 WGS84 网格的源，瓦片是一块轴对齐的墨卡托矩形，用缩放 + 平移就能定位。
对 GCJ-02 网格的源（高德、腾讯），瓦片在**自己的网格**里仍是轴对齐矩形，
但同一个像素落在不同的大地坐标上。这时不能再假设矩形：先求出四个角纠偏后的
世界坐标，再用 :meth:`QTransform.quadToQuad` 解一个仿射变换。

实测残差（广元，四角仿射 vs 逐点纠偏）：

====== ============ ============
级别   四角仿射残差   纯平移残差
====== ============ ============
z11    0.40 像素     0.55 像素
z13    0.033 像素    0.46 像素
z15    0.016 像素    0.39 像素
z17    0.004 像素    0.37 像素
====== ============ ============

两者都在半个像素以内，但仿射的误差随级别升高而收敛到 0，因此统一用仿射：
WGS84 源的四个角本来就构成矩形，仿射退化成缩放 + 平移，结果与手算一致。
"""

from __future__ import annotations

from collections import OrderedDict, deque
from dataclasses import dataclass
from pathlib import Path

from PySide6.QtCore import QObject, QPointF, QUrl, Signal
from PySide6.QtGui import QPainter, QPixmap, QPolygonF, QTransform
from PySide6.QtNetwork import QNetworkAccessManager, QNetworkReply, QNetworkRequest

from fx.paths import get_app_data_dir
from fx.services.ovital.projection import (
    TILE_PIXELS,
    gcj02_mercator_to_wgs84_mercator,
    tile_mercator_bounds,
)
from fx.ui.widgets.tile_sources import (
    ESRI_WORLD_IMAGERY,
    TileGrid,
    TileSource,
)

__all__ = ["XyzTileLayer", "tile_draw_transform", "tile_world_quad"]

_MAX_INFLIGHT = 6
_MEMORY_LIMIT = 180
_USER_AGENT = "fx-map-preview/1.0"

#: 瓦片像素坐标下的四角，顺序与 :func:`tile_world_quad` 的返回值一致。
_TILE_CORNERS = (
    QPointF(0.0, 0.0),
    QPointF(float(TILE_PIXELS), 0.0),
    QPointF(float(TILE_PIXELS), float(TILE_PIXELS)),
    QPointF(0.0, float(TILE_PIXELS)),
)


def tile_world_quad(
    tx: int,
    ty: int,
    zoom: int,
    grid: TileGrid = TileGrid.WGS84,
) -> tuple[tuple[float, float], ...]:
    """
    瓦片四角在世界坐标（WGS84 墨卡托米）中的位置。

    顺序是左上、右上、右下、左下，与 :data:`_TILE_CORNERS` 一一对应。
    对 ``WGS84`` 网格直接返回 ``mercantile`` 的矩形角点；对 ``GCJ02`` 网格
    把角点逐个纠偏，因此结果一般**不再是矩形**。

    参数:
        tx: 瓦片列号。
        ty: 瓦片行号。
        zoom: 级别。
        grid: 瓦片编号所在网格。

    返回:
        四个 ``(x, y)`` 世界坐标。
    """
    west, south, east, north = tile_mercator_bounds(tx, ty, zoom)
    corners = ((west, north), (east, north), (east, south), (west, south))
    if not grid.needs_correction:
        return corners
    xs = [corner[0] for corner in corners]
    ys = [corner[1] for corner in corners]
    fixed_x, fixed_y = gcj02_mercator_to_wgs84_mercator(xs, ys)
    return tuple((float(x), float(y)) for x, y in zip(fixed_x, fixed_y, strict=True))


def tile_draw_transform(
    view: QTransform,
    west: float,
    north: float,
    span: float,
    *,
    grid: TileGrid = TileGrid.WGS84,
    tx: int = 0,
    ty: int = 0,
    zoom: int = 0,
) -> QTransform:
    """
    把一张瓦片的像素坐标变到屏幕。

    像素 ``(0, 0)`` 落在瓦片西北角，``(256, 256)`` 落在东南角。

    不带网格信息时按轴对齐矩形处理（等价于 ``translate(west, north)`` 后缩放）。
    给出 ``grid`` 与瓦片编号时，用四角纠偏后的真实位置解仿射，GCJ-02 源
    因此能和 WGS84 的线路对齐。

    参数:
        view: 世界坐标 → 屏幕的变换（``OvitalMapCanvas._view_transform()``）。
        west: 瓦片西边界，墨卡托米。``grid`` 为 WGS84 时的左边界。
        north: 瓦片北边界，墨卡托米。
        span: WGS84 网格的瓦片跨度（米）。纠偏时不用，仅保持旧调用兼容。
        grid: 瓦片编号所在网格。
        tx: 瓦片列号。``grid`` 为 WGS84 时可省略。
        ty: 瓦片行号。
        zoom: 级别。

    返回:
        瓦片像素坐标 → 屏幕像素坐标的变换。
    """
    if not grid.needs_correction:
        mapped = QTransform(view)
        mapped.translate(west, north)
        mapped.scale(span / TILE_PIXELS, -span / TILE_PIXELS)
        return mapped

    quad = tile_world_quad(tx, ty, zoom, grid)
    world_polygon = QPolygonF([QPointF(x, y) for x, y in quad])
    screen_polygon = QPolygonF([view.map(point) for point in world_polygon])
    mapped = QTransform()
    if not QTransform.quadToQuad(QPolygonF(list(_TILE_CORNERS)), screen_polygon, mapped):
        # 退化（瓦片被压到一条线上）时退回轴对齐，至少不会画出噪点。
        mapped = QTransform(view)
        mapped.translate(west, north)
        mapped.scale(span / TILE_PIXELS, -span / TILE_PIXELS)
    return mapped


@dataclass(slots=True)
class _Pending:
    """一个还没落地的下载请求。"""

    reply: QNetworkReply
    key: tuple[int, int, int]


class XyzTileLayer(QObject):
    """按 ``{z}/{x}/{y}`` 模板取瓦片，内存不够时丢最久未用的，磁盘缓存留下来。"""

    tiles_ready = Signal()
    """有新瓦片可画。画布据此丢掉位图缓存并重绘。"""

    def __init__(
        self,
        parent: QObject | None = None,
        *,
        source: TileSource | None = None,
        url_template: str | None = None,
        cache_dir: Path | None = None,
    ) -> None:
        super().__init__(parent)
        self._source = source if source is not None else (
            ESRI_WORLD_IMAGERY
            if url_template is None
            else TileSource(
                key="custom",
                label="自定义",
                url_template=url_template,
                attribution="",
                grid=TileGrid.WGS84,
            )
        )
        if url_template is not None:
            self._source = TileSource(
                key=self._source.key,
                label=self._source.label,
                url_template=url_template,
                attribution=self._source.attribution,
                grid=self._source.grid,
                min_zoom=self._source.min_zoom,
                max_zoom=self._source.max_zoom,
                opacity=self._source.opacity,
            )
        self._url_template = self._source.url_template
        self._cache_dir = cache_dir if cache_dir is not None else (
            get_app_data_dir() / "map-tiles" / self._source.cache_folder
        )
        self._memory: OrderedDict[tuple[int, int, int], QPixmap] = OrderedDict()
        self._inflight: dict[QNetworkReply, tuple[int, int, int]] = {}
        self._failed: set[tuple[int, int, int]] = set()
        self._queue: deque[tuple[int, int, int]] = deque()
        self._queued: set[tuple[int, int, int]] = set()
        self._alive = True
        self._network = QNetworkAccessManager(self)
        if parent is not None:
            parent.destroyed.connect(self.shutdown)

    @property
    def source(self) -> TileSource:
        """当前数据源。"""
        return self._source

    @property
    def attribution(self) -> str:
        """画在角落里的来源与许可说明。"""
        return self._source.attribution

    def shutdown(self) -> None:
        """停掉未完成的请求。页签销毁时调用，避免回调打到已经释放的画布。"""
        if not self._alive:
            return
        self._alive = False
        self.blockSignals(True)
        self._queue.clear()
        self._queued.clear()
        replies = list(self._inflight)
        self._inflight.clear()
        for reply in replies:
            reply.abort()
            reply.deleteLater()

    def prefetch(self, keys: list[tuple[int, int, int]]) -> None:
        """
        把视口里的瓦片排进队列。

        磁盘上已有的立刻进内存，当前这次绘制就能用。网络请求限流，
        视口移走的请求会被取消，不把带宽花在已经看不见的格子上。
        """
        if not self._alive or not keys:
            return
        wanted = set(keys)
        self._cancel_outside(wanted)
        for key in keys:
            if key in self._memory or key in self._failed or key in self._queued or self._is_inflight(key):
                continue
            if self._load_disk(key):
                continue
            self._queue.append(key)
            self._queued.add(key)
        self._pump()

    def paint(self, painter: QPainter, view: QTransform, keys: list[tuple[int, int, int]]) -> int:
        """
        贴上已在内存中的瓦片。缺的格子若上一级已经有，就用上一级顶着，避免缩放时闪白。

        返回实际画上的张数。
        """
        if not keys:
            return 0
        parents: list[tuple[int, int, int]] = []
        children: list[tuple[int, int, int]] = []
        for key in keys:
            if key in self._memory:
                children.append(key)
                continue
            zoom, tx, ty = key
            if zoom <= 0:
                continue
            parent = (zoom - 1, tx // 2, ty // 2)
            if parent in self._memory:
                parents.append(parent)
        drawn = 0
        painter.save()
        previous_opacity = painter.opacity()
        painter.setOpacity(previous_opacity * self._source.opacity)
        for key in dict.fromkeys(parents):
            self._draw(painter, view, key)
            drawn += 1
        for key in children:
            self._draw(painter, view, key)
            drawn += 1
        painter.setOpacity(previous_opacity)
        painter.restore()
        return drawn

    def unavailable(self, keys: list[tuple[int, int, int]]) -> bool:
        """这些格子都失败了，而且没有在下载。用来提示“影像暂不可用”。"""
        if not keys:
            return False
        for key in keys:
            if key in self._memory or key in self._queued or self._is_inflight(key):
                return False
            zoom, tx, ty = key
            if zoom > 0 and (zoom - 1, tx // 2, ty // 2) in self._memory:
                return False
        return all(key in self._failed for key in keys)

    def _draw(self, painter: QPainter, view: QTransform, key: tuple[int, int, int]) -> None:
        pixmap = self._memory.get(key)
        if pixmap is None or pixmap.isNull():
            return
        self._memory.move_to_end(key)
        zoom, tx, ty = key
        west, _south, east, north = tile_mercator_bounds(tx, ty, zoom)
        painter.setTransform(
            tile_draw_transform(
                view,
                west,
                north,
                east - west,
                grid=self._source.grid,
                tx=tx,
                ty=ty,
                zoom=zoom,
            )
        )
        painter.drawPixmap(0, 0, pixmap)

    def _cancel_outside(self, wanted: set[tuple[int, int, int]]) -> None:
        kept: deque[tuple[int, int, int]] = deque()
        self._queued.clear()
        for key in self._queue:
            if key in wanted and key not in self._queued:
                kept.append(key)
                self._queued.add(key)
        self._queue = kept
        for reply, key in list(self._inflight.items()):
            if key not in wanted:
                self._inflight.pop(reply, None)
                reply.abort()
                reply.deleteLater()

    def _pump(self) -> None:
        if not self._alive:
            return
        while self._queue and len(self._inflight) < _MAX_INFLIGHT:
            key = self._queue.popleft()
            self._queued.discard(key)
            if key in self._memory or key in self._failed or self._is_inflight(key):
                continue
            self._start(key)

    def _start(self, key: tuple[int, int, int]) -> None:
        zoom, tx, ty = key
        url = self._url_template.format(z=zoom, x=tx, y=ty)
        request = QNetworkRequest(QUrl(url))
        request.setRawHeader(b"User-Agent", _USER_AGENT.encode("ascii"))
        request.setTransferTimeout(8000)
        request.setAttribute(
            QNetworkRequest.Attribute.RedirectPolicyAttribute,
            QNetworkRequest.RedirectPolicy.NoLessSafeRedirectPolicy,
        )
        reply = self._network.get(request)
        self._inflight[reply] = key
        reply.finished.connect(lambda r=reply: self._on_finished(r))

    def _on_finished(self, reply: QNetworkReply) -> None:
        key = self._inflight.pop(reply, None)
        reply.deleteLater()
        if not self._alive or key is None:
            self._pump()
            return
        if reply.error() != QNetworkReply.NetworkError.NoError:
            self._failed.add(key)
            self._pump()
            return
        pixmap = QPixmap()
        if not pixmap.loadFromData(reply.readAll()):
            self._failed.add(key)
            self._pump()
            return
        self._remember(key, pixmap)
        self._write_disk(key, pixmap)
        self.tiles_ready.emit()
        self._pump()

    def _remember(self, key: tuple[int, int, int], pixmap: QPixmap) -> None:
        self._memory[key] = pixmap
        self._memory.move_to_end(key)
        while len(self._memory) > _MEMORY_LIMIT:
            self._memory.popitem(last=False)

    def _load_disk(self, key: tuple[int, int, int]) -> bool:
        path = self._path(key)
        if not path.is_file():
            return False
        pixmap = QPixmap(str(path))
        if pixmap.isNull():
            return False
        self._remember(key, pixmap)
        return True

    def _write_disk(self, key: tuple[int, int, int], pixmap: QPixmap) -> None:
        path = self._path(key)
        try:
            path.parent.mkdir(parents=True, exist_ok=True)
            pixmap.save(str(path), "PNG")
        except OSError:
            return

    def _path(self, key: tuple[int, int, int]) -> Path:
        zoom, tx, ty = key
        return self._cache_dir / str(zoom) / str(tx) / f"{ty}.png"

    def _is_inflight(self, key: tuple[int, int, int]) -> bool:
        return key in self._inflight.values()
