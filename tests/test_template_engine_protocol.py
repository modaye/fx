"""模板渲染协议层：格式枚举、按后缀解析的注册表与懒加载导出。"""

from __future__ import annotations

from pathlib import Path

import pytest

from fx.services.template_engine import build_default_registry
from fx.services.template_engine.base import (
    DocumentRenderer,
    RendererRegistry,
    TemplateFormat,
    UnsupportedTemplateFormatError,
)


class _StubRenderer:
    """只实现协议的最小渲染器，用于验证注册表行为。"""

    def __init__(self, template_format: TemplateFormat) -> None:
        self._format = template_format
        self.variables: set[str] = {"占位"}
        self.rendered: list[tuple[Path, dict[str, object], Path]] = []

    @property
    def template_format(self) -> TemplateFormat:
        return self._format

    def extract_variables(self, template_path: Path) -> set[str]:
        del template_path
        return set(self.variables)

    def render_document(
        self,
        template_path: Path,
        context: dict[str, object],
        output_path: Path,
    ) -> None:
        self.rendered.append((template_path, context, output_path))


def test_template_format_round_trips_suffix() -> None:
    assert TemplateFormat.from_path("a/b/模板.DOCX") is TemplateFormat.WORD
    assert TemplateFormat.from_path("报表.xlsx") is TemplateFormat.EXCEL
    assert TemplateFormat.from_suffix("xlsx") is TemplateFormat.EXCEL
    assert TemplateFormat.from_suffix(".pptx") is None
    assert TemplateFormat.from_suffix("") is None
    assert TemplateFormat.from_path("无后缀") is None


def test_template_format_exposes_suffix_and_display_name() -> None:
    assert TemplateFormat.WORD.suffix == ".docx"
    assert TemplateFormat.EXCEL.suffix == ".xlsx"
    assert TemplateFormat.WORD.display_name == "Word"
    assert TemplateFormat.EXCEL.display_name == "Excel"
    assert set(TemplateFormat.all_suffixes()) == {".docx", ".xlsx"}


def test_stub_satisfies_document_renderer_protocol() -> None:
    assert isinstance(_StubRenderer(TemplateFormat.WORD), DocumentRenderer)


def test_registry_resolves_by_suffix() -> None:
    word = _StubRenderer(TemplateFormat.WORD)
    excel = _StubRenderer(TemplateFormat.EXCEL)
    registry = RendererRegistry((word, excel))

    assert registry.resolve("模板.docx") is word
    assert registry.resolve(Path("报表.XLSX")) is excel
    assert registry.supported_suffixes() == (".docx", ".xlsx")
    assert TemplateFormat.EXCEL in registry


def test_registry_rejects_unsupported_suffix_with_readable_message() -> None:
    registry = RendererRegistry((_StubRenderer(TemplateFormat.WORD),))

    with pytest.raises(UnsupportedTemplateFormatError) as exc:
        registry.resolve("模板.pptx")

    message = str(exc.value)
    assert ".pptx" in message
    assert ".docx" in message


def test_registry_reports_registered_but_unknown_format() -> None:
    """格式枚举认识但注册表未登记时，报错只列出已登记的后缀。"""
    registry = RendererRegistry((_StubRenderer(TemplateFormat.WORD),))

    with pytest.raises(UnsupportedTemplateFormatError) as exc:
        registry.resolve("报表.xlsx")

    assert exc.value.supported == (".docx",)


def test_registry_resolve_or_none_swallows_unsupported() -> None:
    registry = RendererRegistry((_StubRenderer(TemplateFormat.WORD),))

    assert registry.resolve_or_none("a.docx") is not None
    assert registry.resolve_or_none("a.pptx") is None


def test_registry_register_replaces_same_format() -> None:
    first = _StubRenderer(TemplateFormat.WORD)
    second = _StubRenderer(TemplateFormat.WORD)
    registry = RendererRegistry((first,))
    registry.register(second)

    assert registry.resolve("a.docx") is second


def test_default_registry_contains_word_and_excel() -> None:
    registry = build_default_registry()

    assert set(registry.supported_suffixes()) == {".docx", ".xlsx"}
    assert registry.resolve("模板.docx").template_format is TemplateFormat.WORD
    assert registry.resolve("模板.xlsx").template_format is TemplateFormat.EXCEL
