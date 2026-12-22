"""图片解码与格式转换的后台线程。

像素解码和重新编码都可能碰到大图，放在界面线程里会把窗口卡住。
线程只碰字节和 :class:`~fx.services.image_codec.ImageCodec`，写回工作区仍在主线程。
"""

from __future__ import annotations

from PySide6.QtCore import QObject, QThread, Signal
from loguru import logger

from fx.services.image_codec import ImageCodec, ImageCodecError, ImageFormat


class ImageDecodeWorker(QThread):
    """把图片字节解码成第一帧 RGBA。"""

    finished_ok = Signal(object)
    """参数为 :class:`~fx.services.image_codec.RenderedFrame`。"""

    failed = Signal(str)

    def __init__(self, data: bytes, codec: ImageCodec, parent: QObject | None = None) -> None:
        super().__init__(parent)
        self._data = data
        self._codec = codec

    def run(self) -> None:  # noqa: D102
        try:
            self.finished_ok.emit(self._codec.render(self._data))
        except ImageCodecError as exc:
            self.failed.emit(str(exc))
        except Exception as exc:  # noqa: BLE001
            logger.exception("解码图片失败")
            self.failed.emit(f"无法读取这张图片：{exc}")


class ImageConvertWorker(QThread):
    """把图片字节写成另一种格式。成功时发出字节，不写文件。"""

    finished_ok = Signal(object)
    """参数为转换后的 ``bytes``。"""

    failed = Signal(str)

    def __init__(
        self,
        data: bytes,
        target: ImageFormat,
        codec: ImageCodec,
        parent: QObject | None = None,
    ) -> None:
        super().__init__(parent)
        self._data = data
        self._target = target
        self._codec = codec

    def run(self) -> None:  # noqa: D102
        try:
            self.finished_ok.emit(self._codec.convert(self._data, self._target))
        except ImageCodecError as exc:
            self.failed.emit(str(exc))
        except Exception as exc:  # noqa: BLE001
            logger.exception("转换图片失败")
            self.failed.emit(f"无法转换这张图片：{exc}")


__all__ = ["ImageConvertWorker", "ImageDecodeWorker"]
