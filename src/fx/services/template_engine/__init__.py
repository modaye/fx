"""模板渲染子包：格式无关协议、注册表，以及 Word / Excel 各格式的实现。

导入本包即可获得协议与注册表；具体格式实现按需加载，避免仅用协议时
就付出 ``docxtpl`` / ``openpyxl`` 的导入代价。
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

from fx.services.template_engine.base import (
    DocumentRenderer,
    RendererRegistry,
    TemplateFormat,
    UnsupportedTemplateFormatError,
)

if TYPE_CHECKING:  # pragma: no cover - 仅用于类型检查
    from fx.services.template_engine.excel.service import ExcelTemplateEngine
    from fx.services.template_engine.service import TemplateEngineService
    from fx.services.template_engine.word_renderer import WordRenderer

_LAZY_EXPORTS: dict[str, str] = {
    "ExcelTemplateEngine": "fx.services.template_engine.excel.service",
    "TemplateEngineService": "fx.services.template_engine.service",
    "WordRenderer": "fx.services.template_engine.word_renderer",
}


def __getattr__(name: str) -> Any:
    """按需导入格式实现，避免仅使用协议时就付出重依赖的导入代价。"""
    module_path = _LAZY_EXPORTS.get(name)
    if module_path is None:
        msg = f"module {__name__!r} has no attribute {name!r}"
        raise AttributeError(msg)
    from importlib import import_module

    module = import_module(module_path)
    value = getattr(module, name)
    globals()[name] = value
    return value


def __dir__() -> list[str]:
    return sorted({*globals(), *_LAZY_EXPORTS})


def build_default_registry() -> RendererRegistry:
    """构造内置渲染器注册表：Word 与 Excel。"""
    from fx.services.template_engine.excel.service import ExcelTemplateEngine
    from fx.services.template_engine.word_renderer import WordRenderer

    return RendererRegistry((WordRenderer(), ExcelTemplateEngine()))


__all__ = [
    "DocumentRenderer",
    "ExcelTemplateEngine",
    "RendererRegistry",
    "TemplateEngineService",
    "TemplateFormat",
    "UnsupportedTemplateFormatError",
    "WordRenderer",
    "build_default_registry",
]
