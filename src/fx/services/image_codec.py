"""常见图片的读取与格式转换。

只处理字节，不碰界面，也不写工作区。预览页负责把这里的像素画出来，
并把转换结果存进虚拟文件系统。

多帧文件（动图 GIF、多页 TIFF）只取第一帧：预览看这一帧，转换也只写这一帧。
带方向标记的 JPEG 会先按 EXIF 转正，避免预览和另存的结果躺着。
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from io import BytesIO
from pathlib import PurePath

from PIL import Image, ImageOps, UnidentifiedImageError

#: JPEG / WebP 有损编码的默认质量（1~100）。
JPEG_QUALITY = 90
WEBP_QUALITY = 90

#: ICO 单张图标的长边上限。超过就按比例缩小，避免写出系统不认的超大图标。
ICO_MAX_EDGE = 256

#: 去掉透明通道时铺在下面的底色。JPEG、BMP 没有透明通道。
_OPAQUE_BACKGROUND = (255, 255, 255)

#: Pillow 读图时会抛出的、应当告诉用户「这张图打不开」的异常。
_READ_ERRORS = (
    UnidentifiedImageError,
    OSError,
    ValueError,
    Image.DecompressionBombError,
)


class ImageCodecError(Exception):
    """图片读不出来，或不能写成目标格式。"""


@dataclass(frozen=True, slots=True)
class ImageFormat:
    """一种可以读、也可以另存的图片容器。"""

    key: str
    """稳定标识，例如 ``jpeg``。界面和测试都用它，不拿显示文字做判断。"""

    label: str
    """给人看的短名，例如 ``JPEG``。"""

    suffix: str
    """另存时使用的扩展名，带点、小写，例如 ``.jpg``。"""

    pillow_format: str
    """Pillow ``Image.save`` 的 format 参数，例如 ``JPEG``。"""

    mime_types: tuple[str, ...]
    """能用来识别这种图片的 MIME。匹配时忽略大小写。"""

    extra_suffixes: tuple[str, ...] = ()
    """同一种格式的其他扩展名。``.jpeg`` 与 ``.jpg`` 都算 JPEG。"""

    flattens_alpha: bool = False
    """为真时先把透明像素铺到白底上再写。JPEG、BMP 需要这样。"""

    quality: int | None = None
    """有损格式的质量。``None`` 表示这种格式不用质量参数。"""

    @property
    def menu_label(self) -> str:
        """下拉框里的一行，例如 ``JPEG (.jpg)``。"""
        return f"{self.label} ({self.suffix})"

    def all_suffixes(self) -> frozenset[str]:
        """这种格式能被识别的全部扩展名（含另存时用的那一个）。"""
        return frozenset({self.suffix, *self.extra_suffixes})


@dataclass(frozen=True, slots=True)
class ImageFacts:
    """一张图的只读概况。宽高是转正之后、即将显示的那一帧。"""

    width: int
    height: int
    mode: str
    frame_count: int
    source_format: str


@dataclass(frozen=True, slots=True)
class RenderedFrame:
    """第一帧的 RGBA 像素，行优先、每行 ``width * 4`` 字节、无填充。"""

    facts: ImageFacts
    rgba: bytes


class ImageFormatCatalog:
    """预览能打开的后缀，以及另存时可以写出的格式。"""

    def __init__(self, formats: Sequence[ImageFormat]) -> None:
        if not formats:
            raise ImageCodecError("至少要有一种图片格式。")
        self._formats = tuple(formats)
        self._by_key = {item.key: item for item in self._formats}
        if len(self._by_key) != len(self._formats):
            raise ImageCodecError("图片格式的 key 不能重复。")
        suffixes: set[str] = set()
        mimes: set[str] = set()
        for item in self._formats:
            suffixes.update(item.all_suffixes())
            mimes.update(mime.lower() for mime in item.mime_types)
        self._suffixes = frozenset(suffixes)
        self._mimes = frozenset(mimes)

    def conversion_formats(self) -> tuple[ImageFormat, ...]:
        """另存下拉框的顺序，与构造时的顺序一致。"""
        return self._formats

    @property
    def suffixes(self) -> frozenset[str]:
        """预览按扩展名识别时使用的全集。"""
        return self._suffixes

    @property
    def mime_types(self) -> frozenset[str]:
        """预览按 MIME 识别时使用的全集。"""
        return self._mimes

    def find(self, key: str) -> ImageFormat | None:
        """按 key 查找。没有这种格式时返回 ``None``。"""
        return self._by_key.get(key)

    def require(self, key: str) -> ImageFormat:
        """按 key 取出格式。没登记过就拒绝转换。"""
        found = self.find(key)
        if found is None:
            raise ImageCodecError(f"不支持转换成 {key}。")
        return found

    def suffixes_for(self, key: str) -> frozenset[str]:
        """某种格式的全部扩展名。key 不存在时抛出 :class:`ImageCodecError`。"""
        return self.require(key).all_suffixes()


def _default_formats() -> tuple[ImageFormat, ...]:
    """桌面预览里常见、Pillow 也能写回的格式。顺序就是下拉框的顺序。"""
    return (
        ImageFormat(
            key="png",
            label="PNG",
            suffix=".png",
            pillow_format="PNG",
            mime_types=("image/png", "image/x-png"),
        ),
        ImageFormat(
            key="jpeg",
            label="JPEG",
            suffix=".jpg",
            pillow_format="JPEG",
            mime_types=("image/jpeg", "image/jpg", "image/pjpeg"),
            extra_suffixes=(".jpeg", ".jpe", ".jfif"),
            flattens_alpha=True,
            quality=JPEG_QUALITY,
        ),
        ImageFormat(
            key="webp",
            label="WebP",
            suffix=".webp",
            pillow_format="WEBP",
            mime_types=("image/webp",),
            quality=WEBP_QUALITY,
        ),
        ImageFormat(
            key="bmp",
            label="BMP",
            suffix=".bmp",
            pillow_format="BMP",
            mime_types=("image/bmp", "image/x-ms-bmp", "image/x-bmp"),
            flattens_alpha=True,
        ),
        ImageFormat(
            key="gif",
            label="GIF",
            suffix=".gif",
            pillow_format="GIF",
            mime_types=("image/gif",),
        ),
        ImageFormat(
            key="tiff",
            label="TIFF",
            suffix=".tif",
            pillow_format="TIFF",
            mime_types=("image/tiff", "image/tif"),
            extra_suffixes=(".tiff",),
        ),
        ImageFormat(
            key="ico",
            label="ICO",
            suffix=".ico",
            pillow_format="ICO",
            mime_types=("image/x-icon", "image/vnd.microsoft.icon", "image/ico"),
        ),
    )


class ImageCodec:
    """把图片字节解码成像素，或写成另一种常见格式。"""

    def __init__(self, catalog: ImageFormatCatalog | None = None) -> None:
        self._catalog = catalog if catalog is not None else DEFAULT_IMAGE_CATALOG

    @property
    def catalog(self) -> ImageFormatCatalog:
        """当前编码器认得的格式目录。"""
        return self._catalog

    def inspect(self, data: bytes) -> ImageFacts:
        """看尺寸、模式和帧数，不保留像素。"""
        frame, facts = _open_first_frame(data)
        frame.close()
        return facts

    def render(self, data: bytes) -> RenderedFrame:
        """解码第一帧，得到可直接交给界面的 RGBA 字节。"""
        frame, facts = _open_first_frame(data)
        try:
            rgba = frame.convert("RGBA")
            raw = rgba.tobytes()
        finally:
            frame.close()
        if len(raw) != facts.width * facts.height * 4:
            raise ImageCodecError("解码后的像素长度与尺寸不符。")
        return RenderedFrame(facts=facts, rgba=raw)

    def convert(self, data: bytes, target: ImageFormat) -> bytes:
        """
        把图片字节写成 ``target``。

        ``target`` 的 key 必须在目录里。多帧文件只写第一帧。
        透明图转 JPEG / BMP 时铺白底。ICO 长边超过 :data:`ICO_MAX_EDGE` 时按比例缩小。
        """
        known = self._catalog.require(target.key)
        frame, _facts = _open_first_frame(data)
        try:
            return _encode(frame, known)
        except ImageCodecError:
            raise
        except (OSError, ValueError) as exc:
            raise ImageCodecError(f"无法保存为 {known.label}：{exc}") from exc
        finally:
            frame.close()

    def converted_name(self, source_name: str, target: ImageFormat) -> str:
        """用源文件名换上目标扩展名，例如 ``照片.PNG`` + JPEG → ``照片.jpg``。"""
        known = self._catalog.require(target.key)
        return converted_filename(source_name, known.suffix)

    def suggested_target(self, source_name: str) -> ImageFormat:
        """另存时的默认目标：已经是 JPEG 就建议 PNG，其余建议 JPEG。"""
        formats = self._catalog.conversion_formats()
        jpeg = self._catalog.find("jpeg")
        png = self._catalog.find("png")
        suffix = PurePath((source_name or "").strip()).suffix.lower()
        if jpeg is not None and png is not None and suffix in jpeg.all_suffixes():
            return png
        if jpeg is not None:
            return jpeg
        return formats[0]


def converted_filename(source_name: str, suffix: str) -> str:
    """把源文件名的最后一个扩展名换成 ``suffix``（需带点）。没有扩展名就直接接上。"""
    text = (source_name or "").strip() or "图片"
    current = PurePath(text).suffix
    if current and text.lower().endswith(current.lower()) and len(text) > len(current):
        stem = text[: -len(current)]
    else:
        stem = text
    stem = stem.strip() or "图片"
    normalized = suffix.lower()
    if not normalized.startswith("."):
        normalized = f".{normalized}"
    return f"{stem}{normalized}"


def _open_first_frame(data: bytes) -> tuple[Image.Image, ImageFacts]:
    """打开字节并取出转正后的第一帧。调用方负责 ``close``。"""
    if not data:
        raise ImageCodecError("图片是空的。")
    try:
        with Image.open(BytesIO(data)) as source:
            source.load()
            frame_count = max(1, int(getattr(source, "n_frames", 1) or 1))
            source_format = (source.format or "").upper()
            oriented = ImageOps.exif_transpose(source)
            if oriented is None:
                raise ImageCodecError("无法读取这张图片。")
            frame = oriented.copy()
    except ImageCodecError:
        raise
    except _READ_ERRORS as exc:
        raise ImageCodecError(f"无法读取这张图片：{exc}") from exc
    width, height = frame.size
    if width <= 0 or height <= 0:
        frame.close()
        raise ImageCodecError("图片尺寸无效。")
    facts = ImageFacts(
        width=width,
        height=height,
        mode=frame.mode,
        frame_count=frame_count,
        source_format=source_format,
    )
    return frame, facts


def _encode(image: Image.Image, fmt: ImageFormat) -> bytes:
    """按格式准备像素并写成字节。"""
    if fmt.pillow_format == "GIF":
        return _encode_gif(image)
    prepared = _flatten_on_white(image) if fmt.flattens_alpha else image.convert("RGBA")
    if fmt.pillow_format == "ICO":
        prepared = _fit_icon(prepared)
    buffer = BytesIO()
    kwargs: dict[str, int | list[tuple[int, int]]] = {}
    if fmt.pillow_format == "JPEG":
        # 4:4:4，避免截图和色块在小图上被色度抽样抹花。
        kwargs["quality"] = _clamp_quality(fmt.quality if fmt.quality is not None else JPEG_QUALITY)
        kwargs["subsampling"] = 0
    elif fmt.quality is not None and fmt.pillow_format == "WEBP":
        kwargs["quality"] = _clamp_quality(fmt.quality)
    if fmt.pillow_format == "ICO":
        # 不传 sizes 时 Pillow 会改成标准正方形图标，把 32×20 缩成 16×10。
        kwargs["sizes"] = [(prepared.width, prepared.height)]
    prepared.save(buffer, format=fmt.pillow_format, **kwargs)
    payload = buffer.getvalue()
    if not payload:
        raise ImageCodecError(f"无法保存为 {fmt.label}。")
    return payload


def _encode_gif(image: Image.Image) -> bytes:
    """写成单帧 GIF。调色板留一个索引给接近透明的像素。"""
    rgba = image.convert("RGBA")
    alpha = rgba.getchannel("A")
    try:
        quantized = rgba.quantize(colors=255, method=Image.Quantize.FASTOCTREE)
    except ValueError:
        quantized = _flatten_on_white(rgba).quantize(colors=256, method=Image.Quantize.MEDIANCUT)
        alpha = None
    buffer = BytesIO()
    save_kwargs: dict[str, int] = {}
    if alpha is not None and alpha.getextrema()[0] < 255:
        transparent = Image.eval(alpha, lambda value: 255 if value < 128 else 0)
        quantized.paste(255, mask=transparent)
        save_kwargs["transparency"] = 255
    quantized.save(buffer, format="GIF", **save_kwargs)
    payload = buffer.getvalue()
    if not payload:
        raise ImageCodecError("无法保存为 GIF。")
    return payload


def _flatten_on_white(image: Image.Image) -> Image.Image:
    """透明像素铺到白底上，得到没有透明通道的 RGB 图。"""
    rgba = image.convert("RGBA")
    background = Image.new("RGB", rgba.size, _OPAQUE_BACKGROUND)
    background.paste(rgba, mask=rgba.getchannel("A"))
    return background


def _fit_icon(image: Image.Image) -> Image.Image:
    """ICO 长边收到 :data:`ICO_MAX_EDGE` 以内，更小的图保持原尺寸。"""
    rgba = image.convert("RGBA")
    if max(rgba.size) <= ICO_MAX_EDGE:
        return rgba
    fitted = rgba.copy()
    fitted.thumbnail((ICO_MAX_EDGE, ICO_MAX_EDGE), Image.Resampling.LANCZOS)
    return fitted


def _clamp_quality(quality: int) -> int:
    """有损质量夹到 1~100。"""
    return max(1, min(100, int(quality)))


DEFAULT_IMAGE_CATALOG = ImageFormatCatalog(_default_formats())
DEFAULT_IMAGE_CODEC = ImageCodec(DEFAULT_IMAGE_CATALOG)

__all__ = [
    "DEFAULT_IMAGE_CATALOG",
    "DEFAULT_IMAGE_CODEC",
    "ICO_MAX_EDGE",
    "JPEG_QUALITY",
    "WEBP_QUALITY",
    "ImageCodec",
    "ImageCodecError",
    "ImageFacts",
    "ImageFormat",
    "ImageFormatCatalog",
    "RenderedFrame",
    "converted_filename",
]
