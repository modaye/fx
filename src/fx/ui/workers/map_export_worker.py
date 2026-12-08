"""后台线程生成地图渲染图。

导出要做三件慢事：拉周边要素（Overpass 一次几秒到几十秒）、下底图瓦片
（几十张，每张几百毫秒）、再用 ``QPainter`` 画一张一两千万像素的图。
任一项放主线程都会让窗口假死，因此整条链路都在这个线程里跑。

线程只回传**字节**和统计，不回传 ``QImage``：``QImage`` 是隐式共享的，
跨线程传本身安全，但让 worker 负责编码成 PNG/JPEG 可以省掉主线程一次大块拷贝，
也避免调用方忘了编码格式。
"""

from __future__ import annotations

from pathlib import Path

from loguru import logger
from PySide6.QtCore import QBuffer, QIODevice, QObject, QThread, Signal

from fx.services.map_context import ContextBundle, fetch_context
from fx.services.map_export import (
    ExportOptions,
    ExportResult,
    ImageFormat,
    render_map_image,
)
from fx.services.ovital import OvitalMapError, read_ovital_bytes
from fx.services.virtual_fs import VirtualFsService

__all__ = ["MapExportWorker", "default_export_output_name"]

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


class MapExportWorker(QThread):
    """在后台完成「取周边要素 → 取底图 → 画图 → 编码」。"""

    finished_ok = Signal(object, object)
    """成功时携带 ``(ExportResult, bytes)``。"""

    failed = Signal(str)
    """失败时携带面向用户的中文说明。"""

    progress = Signal(str)
    """阶段性进度，直接显示在状态栏。"""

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
        parent: QObject | None = None,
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

    def run(self) -> None:  # type: ignore[override]
        try:
            self._run_export()
        except Exception as exc:  # noqa: BLE001
            if self.isInterruptionRequested():
                return
            logger.exception("导出地图渲染图失败: node_id={} file={!r}", self._node_id, self._filename)
            self.failed.emit(_describe_failure(exc))

    def _run_export(self) -> None:
        """实际流程。抽出独立方法，让 ``run`` 只管异常兜底。"""
        self.progress.emit("正在读取地图…")
        data = self._vfs.read_file_bytes(self._node_id)
        if self.isInterruptionRequested():
            return
        document = read_ovital_bytes(data, filename=self._filename, should_stop=self.isInterruptionRequested)
        if self.isInterruptionRequested():
            return

        context: ContextBundle | None = None
        if self._fetch_surroundings:
            bounds = document.bounds()
            if bounds is None:
                self.progress.emit("地图没有坐标，跳过周边要素。")
            else:
                self.progress.emit("正在获取周边河流、道路、村庄…")
                context = fetch_context(
                    bounds,
                    should_stop=self.isInterruptionRequested,
                    offline_data=self._offline_data,
                    allow_network=self._allow_network,
                )
                if self.isInterruptionRequested():
                    return
                if context.is_empty:
                    # 空结果有三种原因，提示要区分开：
                    # 网络失败可重试、缺本地数据要配置、确实没有是正常情况。
                    note = context.attribution.strip()
                    if note:
                        self.progress.emit(note)
                    else:
                        self.progress.emit("没有取到周边要素，导出的图只包含项目自身内容。")

        self.progress.emit("正在绘制导出图…")
        result = render_map_image(document, context, self._options)
        if self.isInterruptionRequested():
            return

        payload = _encode(result, self._options.image_format, self._options.jpeg_quality)
        self.finished_ok.emit(result, payload)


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


def _describe_failure(exc: BaseException) -> str:
    """把异常收成一句能给用户看的中文说明。"""
    if isinstance(exc, OvitalMapError):
        return str(exc).strip() or "无法读取这份地图文件。"
    if isinstance(exc, ValueError):
        return str(exc).strip() or "导出参数不合法。"
    if isinstance(exc, FileNotFoundError):
        return "找不到地图文件。"
    return f"导出失败：{type(exc).__name__}"
