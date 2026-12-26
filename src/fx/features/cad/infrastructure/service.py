"""DWG/DXF 图纸能力：统一封装第三方 ``cadcore`` 与 ``cad_editor`` 的可用性与加载路径。

## 职责边界

本模块是 fx 里**唯一**直接触碰 ``cadcore`` / ``cad_editor`` 的地方。其余各层
（Tab、Provider、Worker）只依赖这里的接口，因此第三方库缺失或版本不兼容时，
只会在本模块优雅降级，不会让整个应用启动失败。

## 为什么必须用 wheel 而不是源码目录

``cadcore`` 是 Rust 编译扩展，wheel 内嵌 86 个 SHX 工程字体，而源码目录安装没有。
缺字体时工程图文字会静默退回系统字体（方块字 vs 单线工程字），这种退化极难发现，
所以 :func:`diagnose` 会显式检查字体是否就位。

## VFS 与本地文件

``cadcore`` 只接受本地文件路径，不认虚拟文件系统。因此需要先把节点字节写到
临时文件再交给它——与 :class:`~fx.ui.tabs.pdf_preview_tab.PdfPreviewTab` 的做法一致。
本模块只负责「写出临时副本」，临时文件的生命周期由调用方（Tab）负责。
"""

from __future__ import annotations

import contextlib
import hashlib
import importlib
import os
import tempfile
from collections import OrderedDict
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING, Any

from loguru import logger

if TYPE_CHECKING:  # pragma: no cover - 仅用于类型标注
    from fx.core.vfs.service import VirtualFsService

#: 可作为 CAD 图纸打开的扩展名（``cadcore`` 支持 DWG 与 DXF）。
CAD_SUFFIXES: tuple[str, ...] = (".dwg", ".dxf")

#: 文件树图标与 MIME 判定用的扩展名集合。
CAD_SUFFIX_SET = frozenset(CAD_SUFFIXES)

#: 图纸常见 MIME（不同系统/注册表来源不一致，故一并识别）。
CAD_MIME_TYPES = frozenset(
    {
        "image/vnd.dwg",
        "image/vnd.dxf",
        "application/acad",
        "application/x-acad",
        "application/dwg",
        "application/dxf",
    }
)

#: 临时文件前缀；与 PDF 预览保持一致风格，便于清理脚本识别。
_TEMP_PREFIX = "fx_cad_"


@dataclass(frozen=True, slots=True)
class CadAvailability:
    """``cadcore`` 与 ``cad_editor`` 的可用性诊断结果。"""

    available: bool
    """两者都能导入时为 ``True``；否则 Tab 不应注册。"""

    reason: str = ""
    """不可用的原因，供日志与状态栏提示使用。"""

    shx_font_count: int = 0
    """随包 SHX 字体数量；0 表示字体缺失，工程图文字会退化成系统字体。"""

    version: str = ""


def _import_cadcore() -> Any | None:
    """尝试导入 ``cadcore``；失败返回 ``None`` 并记日志。"""
    try:
        return importlib.import_module("cadcore")
    except Exception as exc:  # noqa: BLE001
        logger.debug("cadcore 不可用，CAD 预览将不启用: {}: {}", type(exc).__name__, exc)
        return None


def harden_canvas_chrome() -> None:
    """
    挡住 ``cad_editor`` 浮动条在半销毁后的事件过滤崩溃。

    视口删除时 ``CanvasChrome.viewport`` 可能已被清掉，但事件过滤器仍会收到
    Resize/Show。缺属性时必须直接放过，否则 Qt 事件循环会把异常抛给宿主。
    """
    try:
        module = importlib.import_module("cad_editor.canvas_chrome")
    except Exception:  # noqa: BLE001
        return
    chrome_cls = getattr(module, "CanvasChrome", None)
    if chrome_cls is None or getattr(chrome_cls, "_fx_chrome_event_filter_hardened", False):
        return

    def _wrap(method_name: str, *, missing_result: object) -> None:
        original = getattr(chrome_cls, method_name)

        def wrapped(self, *args, **kwargs):  # noqa: ANN001
            if getattr(self, "viewport", None) is None:
                return missing_result
            try:
                return original(self, *args, **kwargs)
            except (AttributeError, RuntimeError):
                return missing_result

        wrapped.__name__ = method_name
        wrapped.__doc__ = getattr(original, "__doc__", None)
        setattr(chrome_cls, method_name, wrapped)

    _wrap("eventFilter", missing_result=False)
    _wrap("layout", missing_result=None)
    _wrap("apply", missing_result=None)
    _wrap("_sync_active_command", missing_result=None)
    chrome_cls._fx_chrome_event_filter_hardened = True


def _import_canvas_class() -> Any | None:
    """尝试导入 ``cad_editor.CadCanvas``；失败返回 ``None``。"""
    try:
        module = importlib.import_module("cad_editor")
    except Exception as exc:  # noqa: BLE001
        logger.debug("cad_editor 不可用，CAD 预览将不启用: {}: {}", type(exc).__name__, exc)
        return None
    harden_canvas_chrome()
    return getattr(module, "CadCanvas", None)


def create_cad_canvas(parent: Any | None = None, *, with_palette: bool = True) -> Any | None:
    """构造 CAD 画布；依赖缺失时返回 ``None``。"""
    canvas_class = _import_canvas_class()
    if canvas_class is None:
        return None
    return canvas_class(parent, with_palette=with_palette)


def release_cad_canvas(canvas: Any | None) -> None:
    """
    卸下文档、拆掉浮动条过滤器，再把画布排入删除队列。

    关页走 ``deleteLater`` 时不会自动停掉视口上的事件过滤器。
    """
    if canvas is None:
        return
    chrome = getattr(canvas, "_chrome", None)
    viewport = None
    with contextlib.suppress(Exception):
        viewport = canvas.viewport
    if viewport is None:
        viewport = getattr(canvas, "_viewport", None)
    if chrome is not None and viewport is not None:
        with contextlib.suppress(Exception):
            viewport.removeEventFilter(chrome)
    with contextlib.suppress(Exception):
        canvas.close_document()
    with contextlib.suppress(Exception):
        canvas.hide()
        canvas.setParent(None)
    with contextlib.suppress(Exception):
        canvas.deleteLater()


def _count_bundled_shx_fonts(cadcore: Any) -> int:
    """统计随包 SHX 字体数量；目录不存在或读取失败时返回 0。"""
    try:
        fonts_dir = Path(cadcore.__file__).parent / "fonts"
        if not fonts_dir.is_dir():
            return 0
        return sum(1 for _ in fonts_dir.glob("*.shx"))
    except Exception:  # noqa: BLE001
        return 0


def diagnose() -> CadAvailability:
    """检查 CAD 能力是否可用，并给出诊断信息。"""
    cadcore = _import_cadcore()
    if cadcore is None:
        return CadAvailability(False, "缺少 cadcore 扩展模块（DWG 读写依赖 Rust 编译产物）")

    canvas_class = _import_canvas_class()
    if canvas_class is None:
        return CadAvailability(False, "缺少 cad_editor 包（画布与命令系统）")
    harden_canvas_chrome()

    if not hasattr(cadcore, "CadDocument"):
        return CadAvailability(False, "cadcore 版本不匹配：缺少 CadDocument（可能装成了源码存根）")

    font_count = _count_bundled_shx_fonts(cadcore)
    if font_count == 0:
        # 不算致命：仍可看图，只是文字字形退化。用 warning 提醒，便于排查。
        logger.warning(
            "cadcore 随包 SHX 字体缺失，工程图文字可能退化为系统字体；"
            "请确认安装的是 wheel 而非源码目录"
        )

    version = str(getattr(cadcore, "__version__", "") or "0.1.0")
    return CadAvailability(True, "", font_count, version)


def is_available() -> bool:
    """CAD 预览能力是否可用（供 Tab 注册与 UI 决定是否显示入口）。"""
    return diagnose().available


def canvas_available() -> bool:
    """画布是否可构造；与 :func:`is_available` 同义，供 UI 层语义化调用。"""
    return is_available()


_CAD_DOCUMENT_CACHE: OrderedDict[str, object] = OrderedDict()
_CAD_DOCUMENT_CACHE_LIMIT = 4


def cad_bytes_digest(data: bytes) -> str:
    """图纸字节的内容摘要，用来判断关掉再打开的是不是同一份图。"""
    return hashlib.sha256(data).hexdigest()


def cad_source_unchanged(current: bytes, source_digest: str) -> bool:
    """工作区当前字节是否仍是打开图纸时记下的那一份。"""
    if not source_digest:
        return True
    return cad_bytes_digest(current) == source_digest


def take_cached_cad_document(digest: str) -> object | None:
    """取出上次关掉时留下的未改动图纸。取出后缓存不再持有，避免两页共用一份文档。"""
    document = _CAD_DOCUMENT_CACHE.pop(digest, None)
    return document


def remember_cad_document(digest: str, document: object) -> None:
    """页签关闭且图纸没改过时留下解析结果，下次打开不必重新解析。"""
    if not digest or document is None:
        return
    _CAD_DOCUMENT_CACHE[digest] = document
    _CAD_DOCUMENT_CACHE.move_to_end(digest)
    while len(_CAD_DOCUMENT_CACHE) > _CAD_DOCUMENT_CACHE_LIMIT:
        _CAD_DOCUMENT_CACHE.popitem(last=False)


def drop_cached_cad_document(digest: str) -> None:
    """图纸已改写或即将被改写时丢掉缓存。"""
    _CAD_DOCUMENT_CACHE.pop(digest, None)


def clear_cad_document_cache() -> None:
    """测试或工作区切换时清空。"""
    _CAD_DOCUMENT_CACHE.clear()


class CadDocumentLoader:
    """
    把 VFS 节点字节落成本地临时文件，再交给 ``cadcore`` 打开。

    ``cadcore`` 只认本地路径，因此这是 VFS 与 CAD 能力之间的必需适配层。
    临时文件由调用方在页签关闭时删除（参见 :meth:`release`）。
    """

    def __init__(self, vfs: VirtualFsService) -> None:
        self._vfs = vfs
        self._temp_paths: dict[str, Path] = {}

    def materialize(self, node_id: str, filename: str) -> Path:
        """
        读出节点字节并写成临时文件，返回其本地路径。

        同一节点重复调用会复用已有临时文件（内容不重复落盘）。
        """
        cached = self._temp_paths.get(node_id)
        if cached is not None and cached.is_file():
            return cached

        data = self._vfs.read_file_bytes(node_id)
        return self.materialize_bytes(node_id, filename, data)

    def materialize_bytes(self, node_id: str, filename: str, data: bytes) -> Path:
        """把已经读出的字节写成临时文件。工作线程用这条，不再碰目录库会话。"""
        cached = self._temp_paths.get(node_id)
        if cached is not None and cached.is_file():
            return cached
        suffix = Path(filename).suffix.lower()
        if suffix not in CAD_SUFFIX_SET:
            suffix = CAD_SUFFIXES[0]

        fd, raw_path = tempfile.mkstemp(prefix=_TEMP_PREFIX, suffix=suffix)
        try:
            with os.fdopen(fd, "wb") as handle:
                handle.write(data)
        except Exception:
            # 写入失败时确保不会遗留半成品文件。
            Path(raw_path).unlink(missing_ok=True)
            raise

        path = Path(raw_path).resolve()
        self._temp_paths[node_id] = path
        logger.debug("CAD 临时副本已生成: node_id={} path={} size={}", node_id, path, len(data))
        return path

    def release(self, node_id: str) -> None:
        """删除某个节点对应的临时文件（页签关闭时调用）。"""
        path = self._temp_paths.pop(node_id, None)
        if path is None:
            return
        try:
            path.unlink(missing_ok=True)
        except OSError as exc:
            logger.debug("CAD 临时文件删除失败: path={} 错误={}", path, exc)

    def release_all(self) -> None:
        """删除全部临时文件（应用退出或批量关闭时调用）。"""
        for node_id in list(self._temp_paths):
            self.release(node_id)

    @property
    def cached_node_ids(self) -> tuple[str, ...]:
        """当前持有临时副本的节点 id，便于测试与诊断。"""
        return tuple(self._temp_paths)


__all__ = [
    "CAD_MIME_TYPES",
    "CAD_SUFFIX_SET",
    "CAD_SUFFIXES",
    "CadAvailability",
    "CadDocumentLoader",
    "cad_bytes_digest",
    "canvas_available",
    "clear_cad_document_cache",
    "create_cad_canvas",
    "diagnose",
    "drop_cached_cad_document",
    "harden_canvas_chrome",
    "is_available",
    "release_cad_canvas",
    "remember_cad_document",
    "take_cached_cad_document",
]
