"""CAD 画布工厂。画布创建与释放属于 Presentation，不进入 Application API。"""

from __future__ import annotations

import contextlib
import importlib
from typing import Any

from loguru import logger


def harden_canvas_chrome() -> None:
    """挡住 ``cad_editor`` 浮动条在半销毁后的事件过滤崩溃。"""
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
    """卸下文档、拆掉浮动条过滤器，再把画布排入删除队列。"""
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


__all__ = [
    "create_cad_canvas",
    "harden_canvas_chrome",
    "release_cad_canvas",
]
