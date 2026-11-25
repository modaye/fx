"""XYZ 卫星瓦片。

瓦片范围来自 ``mercantile``，和线路的 EPSG:3857 是同一套坐标。下载在 ``QNetworkAccessManager`` 里异步进行，
画布只贴已经在内存或磁盘里的图；拖动期间不发起新请求。
"""

from __future__ import annotations

from collections import OrderedDict, deque
from pathlib import Path

from PySide6.QtCore import QObject, QUrl, Signal
from PySide6.QtGui import QPainter, QPixmap, QTransform
from PySide6.QtNetwork import QNetworkAccessManager, QNetworkReply, QNetworkRequest

from fx.paths import get_app_data_dir
from fx.services.ovital.projection import TILE_PIXELS, tile_mercator_bounds

__all__ = ["ESRI_WORLD_IMAGERY", "XyzTileLayer", "tile_draw_transform"]

#: Esri 全球影像。模板里 y 在 x 前面，和该服务的路径一致。
ESRI_WORLD_IMAGERY = (
    "https://server.arcgisonline.com/ArcGIS/rest/services/World_Imagery/MapServer/tile/{z}/{y}/{x}"
)
_ATTRIBUTION = "影像 © Esri"
_MAX_INFLIGHT = 6
_MEMORY_LIMIT = 180
_USER_AGENT = "fx-map-preview/1.0"


def tile_draw_transform(view: QTransform, west: float, north: float, span: float) -> QTransform:
    """
    把一张瓦片的像素坐标变到屏幕。

    像素 (0, 0) 落在瓦片西北角，(256, 256) 落在东南角。先变到墨卡托，再套用视图变换，
    这样影像和同一变换下的线路对齐。
    """
    mapped = QTransform(view)
    mapped.translate(west, north)
    mapped.scale(span / TILE_PIXELS, -span / TILE_PIXELS)
    return mapped


class XyzTileLayer(QObject):
    """按 ``{z}/{x}/{y}`` 模板取瓦片，内存不够时丢最久未用的，磁盘缓存留下来。"""

    tiles_ready = Signal()
    """有新瓦片可画。画布据此丢掉位图缓存并重绘。"""

    def __init__(
        self,
        parent: QObject | None = None,
        *,
        url_template: str = ESRI_WORLD_IMAGERY,
        cache_dir: Path | None = None,
    ) -> None:
        super().__init__(parent)
        self._url_template = url_template
        self._cache_dir = cache_dir if cache_dir is not None else get_app_data_dir() / "map-tiles" / "esri-world-imagery"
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
    def attribution(self) -> str:
        """画在角落里的影像来源。"""
        return _ATTRIBUTION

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
        for key in dict.fromkeys(parents):
            self._draw(painter, view, key)
            drawn += 1
        for key in children:
            self._draw(painter, view, key)
            drawn += 1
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
        painter.setTransform(tile_draw_transform(view, west, north, east - west))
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
