"""后台线程生成地图渲染图。

导出要做三件慢事：拉周边要素（Overpass 一次几秒到几十秒）、下底图瓦片
（几十张，每张几百毫秒）、再用 ``QPainter`` 画一张一两千万像素的图。
任一项放主线程都会让窗口假死，因此整条链路都在这个线程里跑。

线程只回传**字节**和统计，不回传 ``QImage``：``QImage`` 是隐式共享的，
跨线程传本身安全，但让 worker 负责编码成 PNG/JPEG 可以省掉主线程一次大块拷贝，
也避免调用方忘了编码格式。
"""

from __future__ import annotations

from dataclasses import replace
from pathlib import Path

from loguru import logger
from PySide6.QtCore import QBuffer, QIODevice, QObject, QThread, Signal

from fx.features.map.application.api import (
    ContextBundle,
    ExportOptions,
    ExportResult,
    ImageFormat,
    OvitalMapError,
    fetch_context,
    read_ovital_bytes,
    render_map_image,
)
from fx.core.vfs.service import VirtualFsService
from fx.presentation.adapters.qt_task_worker import TaskBoundMixin

__all__ = [
    "MapExportWorker",
    "default_export_output_name",
    "query_bounds_cover",
    "surrounding_query_bounds",
]

#: 导出图文件名后缀。与 :class:`ImageFormat` 一一对应。
_SUFFIX_BY_FORMAT = {
    ImageFormat.PNG: ".png",
    ImageFormat.JPEG: ".jpg",
}


def default_export_output_name(source_filename: str, image_format: ImageFormat = ImageFormat.PNG) -> str:
    """由源文件名推导导出图名称：``阿坝施工7标.ovkml`` → ``阿坝施工7标-环境图.png``。"""
    from pathlib import Path

    from fx.domain.windows_filename import sanitize_windows_filename

    stem = sanitize_windows_filename(Path(source_filename).stem, fallback="未命名")
    return f"{stem}-环境图{_SUFFIX_BY_FORMAT[image_format]}"


class MapExportWorker(QThread, TaskBoundMixin):
    """在后台完成「取周边要素 → 取底图 → 画图 → 编码」。"""

    finished_ok = Signal(object, object)
    """成功时携带 ``(ExportResult, bytes)``。"""

    partial_ok = Signal(object, object)
    """预览的中间结果。先给出已经能画的图，底图和周边随后补上。"""

    failed = Signal(str)
    """失败时携带面向用户的中文说明。"""

    progress = Signal(str)
    """阶段性进度，直接显示在状态栏。"""

    context_loaded = Signal(object)
    """周边要素已经确定。预览改标题、图例时可以复用，不必再查一遍。"""

    def __init__(
        self,
        vfs: VirtualFsService,
        node_id: str,
        filename: str,
        options: ExportOptions,
        *,
        fetch_surroundings: bool = True,
        offline_data: Path | None = None,
        allow_network: bool = True,
        prepared_context: ContextBundle | None = None,
        reuse_context: bool = False,
        progressive: bool = False,
        parent: QObject | None = None,
        data: bytes | None = None,
    ) -> None:
        """
        参数:
            vfs: 用于读取源文件的虚拟文件系统。
            node_id: 源文件节点。
            filename: 源文件名，用于按后缀判断格式。
            options: 导出参数。
            fetch_surroundings: 是否拉取河流/道路/村庄。纯出项目要素时可关掉。
            offline_data: 本地 OSM 数据文件。给了它就优先用本地数据，不联网。
            allow_network: 是否允许联网查 Overpass。工地现场设 ``False``，
                只用缓存与本地数据。
            prepared_context: 已经取到的周边要素。只在 ``reuse_context`` 时使用。
            reuse_context: 为真时不再查 Overpass，直接用 ``prepared_context``。
                预览里只改标题或图例时走这条，避免每改一项都等一次网络。
            progressive: 为真时先交出本地已能画的预览，再补底图和周边。
                正式保存仍等全部完成，避免把半成品写进工作区。
            parent: Qt 父对象。
        """
        super().__init__(parent)
        self._vfs = vfs
        self._node_id = node_id
        self._filename = filename
        self._options = options
        self._fetch_surroundings = fetch_surroundings
        self._offline_data = offline_data
        self._allow_network = allow_network
        self._prepared_context = prepared_context
        self._reuse_context = reuse_context
        self._progressive = progressive
        self._data = data

    def run(self) -> None:  # type: ignore[override]
        try:
            self._run_export()
        except Exception as exc:  # noqa: BLE001
            if self.is_cancel_requested():
                self.note_cancelled()
                return
            logger.exception("导出地图渲染图失败: node_id={} file={!r}", self._node_id, self._filename)
            message = _describe_failure(exc)
            self.note_failure(message)
            self.failed.emit(message)

    def _run_export(self) -> None:
        """实际流程。抽出独立方法，让 ``run`` 只管异常兜底。"""
        self.progress.emit("正在读取地图…")
        data = self._data if self._data is not None else self._vfs.read_file_bytes(self._node_id)
        if self.is_cancel_requested():
            self.note_cancelled()
            return
        document = read_ovital_bytes(data, filename=self._filename, should_stop=self.is_cancel_requested)
        if self.is_cancel_requested():
            self.note_cancelled()
            return
        options = self._options
        if options.annotations is None and self._data is None:
            node = self._vfs.get(self._node_id)
            if node is not None:
                from fx.features.map.application.api import load_annotations_for_map

                options = replace(options, annotations=load_annotations_for_map(self._vfs, node, data))

        context: ContextBundle | None = None
        if self._progressive:
            context = self._load_context(document, options, allow_network=False)
            if self.is_cancel_requested():
                self.note_cancelled()
                return
            self.progress.emit("先显示已有的线路和底图…")
            local = self._render_payload(
                document,
                context,
                replace(options, allow_network=False),
            )
            if local is None:
                return
            self.partial_ok.emit(*local)
            if self.is_cancel_requested():
                self.note_cancelled()
                return
            if (
                options.basemap is not None
                and options.allow_network
                and self._allow_network
                and _basemap_incomplete(local[0])
            ):
                self.progress.emit("正在补齐底图…")
                tiled = self._render_payload(document, context, options)
                if tiled is None:
                    return
                self.partial_ok.emit(*tiled)
                if self.is_cancel_requested():
                    self.note_cancelled()
                    return

        context = self._load_context(document, options, allow_network=self._allow_network)
        if self.is_cancel_requested():
            self.note_cancelled()
            return
        self.context_loaded.emit(context)
        kind = "成品图" if options.sheet_chrome else "预览图"
        self.progress.emit(f"正在绘制{kind}（{options.width}×{options.height}）…")
        final = self._render_payload(document, context, options)
        if final is None:
            return
        result, payload = final
        self.note_success(payload)
        self.finished_ok.emit(result, payload)

    def _load_context(
        self,
        document,
        options: ExportOptions,
        *,
        allow_network: bool,
    ) -> ContextBundle | None:
        """按当前阶段取周边要素。预览第一帧只读本地，避免先卡在 Overpass。"""
        if self._reuse_context:
            context = self._prepared_context
            count = 0 if context is None else len(context.features)
            self.progress.emit(f"沿用已取到的周边要素，共 {count} 个。")
            return context
        if not self._fetch_surroundings:
            self.progress.emit("未勾选周边图层，跳过河流、道路和村庄。")
            return None
        bounds = surrounding_query_bounds(document, options)
        if bounds is None:
            self.progress.emit("地图没有坐标，跳过周边要素。")
            return None
        context = fetch_context(
            bounds,
            should_stop=self.is_cancel_requested,
            offline_data=self._offline_data,
            allow_network=allow_network,
            on_progress=self.progress.emit,
            road_source=getattr(options, "road_source", "osm"),
        )
        if context.is_empty:
            note = context.attribution.strip()
            if note:
                self.progress.emit(note)
            else:
                self.progress.emit("没有取到周边要素，导出的图只包含项目自身内容。")
        return context

    def _render_payload(
        self,
        document,
        context: ContextBundle | None,
        options: ExportOptions,
    ) -> tuple[ExportResult, bytes] | None:
        """画一张图并编码。取消时返回 ``None``，由调用方结束线程。"""
        result = render_map_image(
            document,
            context,
            options,
            should_stop=self.is_cancel_requested,
            on_progress=self.progress.emit,
        )
        if self.is_cancel_requested():
            self.note_cancelled()
            return None
        self.progress.emit("正在编码图片…")
        payload = _encode(result, self._options.image_format, self._options.jpeg_quality)
        return result, payload


def surrounding_query_bounds(document, options: ExportOptions) -> tuple[float, float, float, float] | None:
    """
    周边要素的查询范围，单位是 WGS84 经纬度。

    框选导出时只查框选这一块。有斜框四角时按四角取经纬度外包，
    不再用走廊放平后放大的外接盒。
    """
    from fx.features.map.application.api import mercator_to_lonlat

    if options.viewport_quad and len(options.viewport_quad) >= 4:
        xs = [float(point[0]) for point in options.viewport_quad[:4]]
        ys = [float(point[1]) for point in options.viewport_quad[:4]]
        lons, lats = mercator_to_lonlat(xs, ys)
        return _pad_lonlat_bounds(
            float(min(lons)),
            float(min(lats)),
            float(max(lons)),
            float(max(lats)),
        )
    if options.viewport is not None:
        west, south, east, north = options.viewport
        pad_x = max((east - west) * 0.02, 20.0)
        pad_y = max((north - south) * 0.02, 20.0)
        lons, lats = mercator_to_lonlat(
            [west - pad_x, east + pad_x],
            [south - pad_y, north + pad_y],
        )
        return float(min(lons)), float(min(lats)), float(max(lons)), float(max(lats))
    bounds = document.bounds()
    if bounds is None:
        return None
    from fx.features.map.application.api import lonlat_bounds_to_wgs84

    crs = options.source_crs or document.source_crs
    return lonlat_bounds_to_wgs84(bounds, crs)


def query_bounds_cover(
    cached: tuple[float, float, float, float] | None,
    needed: tuple[float, float, float, float] | None,
) -> bool:
    """上次取过的经纬度范围是否已经包住这一次要查的范围。"""
    if cached is None or needed is None:
        return False
    west, south, east, north = _pad_lonlat_bounds(*cached)
    return west <= needed[0] and south <= needed[1] and east >= needed[2] and north >= needed[3]


def _pad_lonlat_bounds(
    west: float,
    south: float,
    east: float,
    north: float,
) -> tuple[float, float, float, float]:
    """给查询范围留一点边，避免贴边的路和村庄被裁掉。"""
    pad_lon = max((east - west) * 0.02, 1e-4)
    pad_lat = max((north - south) * 0.02, 1e-4)
    return west - pad_lon, south - pad_lat, east + pad_lon, north + pad_lat


def _surrounding_bounds(document, options: ExportOptions) -> tuple[float, float, float, float] | None:
    """旧名，转给 :func:`surrounding_query_bounds`。"""
    return surrounding_query_bounds(document, options)


def _encode(result: ExportResult, image_format: ImageFormat, jpeg_quality: int) -> bytes:
    """
    把 ``QImage`` 编码成字节。

    用 ``QBuffer`` 而不是 ``QImage.save(path)``：写盘由主线程统一走工作区接口，
    worker 只负责产出字节，避免两边同时碰文件。
    """
    buffer = QBuffer()
    buffer.open(QIODevice.OpenModeFlag.WriteOnly)
    if image_format is ImageFormat.JPEG:
        saved = result.image.save(buffer, "JPG", _clamp_quality(jpeg_quality))
    else:
        saved = result.image.save(buffer, "PNG")
    payload = bytes(buffer.data())
    buffer.close()
    if not saved or not payload:
        raise RuntimeError("图片编码失败，没有得到任何字节。")
    return payload


def _clamp_quality(quality: int) -> int:
    """JPEG 质量夹到 1~100。"""
    return max(1, min(100, quality))


def _basemap_incomplete(result: ExportResult) -> bool:
    """本地缓存没铺满时，预览还要再联网补瓦片。"""
    if result.basemap_missing or result.tile_count == 0:
        return True
    return any("瓦片缺失" in item or "没取到" in item for item in result.warnings)


def _describe_failure(exc: BaseException) -> str:
    """把异常收成一句能给用户看的中文说明。"""
    if isinstance(exc, OvitalMapError):
        return str(exc).strip() or "无法读取这份地图文件。"
    if isinstance(exc, ValueError):
        return str(exc).strip() or "导出参数不合法。"
    if isinstance(exc, FileNotFoundError):
        return "找不到地图文件。"
    return f"导出失败：{type(exc).__name__}"
