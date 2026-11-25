"""模板渲染的格式无关契约：格式枚举、渲染器协议与按后缀解析的注册表。

批量生成只依赖这里的抽象，具体格式（Word / Excel）由各自的渲染器实现。
新增一种模板格式时只需实现 :class:`DocumentRenderer` 并在
:class:`RendererRegistry` 中登记，批量编排、命名与落盘逻辑无需改动。
"""

from __future__ import annotations

from enum import StrEnum
from pathlib import Path
from typing import Any, Protocol, runtime_checkable


class TemplateFormat(StrEnum):
    """受支持的模板格式，取值即模板文件后缀（含点号，便于直接与 ``Path.suffix`` 比对）。"""

    WORD = ".docx"
    EXCEL = ".xlsx"

    @property
    def suffix(self) -> str:
        """该格式要求的输出文件后缀。"""
        return self.value

    @classmethod
    def from_path(cls, path: str | Path) -> TemplateFormat | None:
        """按文件后缀推断格式；不受支持时返回 ``None``。"""
        return cls.from_suffix(Path(path).suffix)

    @classmethod
    def from_suffix(cls, suffix: str) -> TemplateFormat | None:
        """按后缀推断格式；大小写不敏感，不受支持时返回 ``None``。"""
        text = str(suffix or "").strip().lower()
        if not text:
            return None
        if not text.startswith("."):
            text = f".{text}"
        for member in cls:
            if member.value == text:
                return member
        return None

    @classmethod
    def all_suffixes(cls) -> tuple[str, ...]:
        """全部受支持的后缀，供模板路径白名单与文件对话框过滤使用。"""
        return tuple(member.value for member in cls)

    @property
    def display_name(self) -> str:
        """面向用户的中文格式名。"""
        return _DISPLAY_NAMES[self]


_DISPLAY_NAMES: dict[TemplateFormat, str] = {
    TemplateFormat.WORD: "Word",
    TemplateFormat.EXCEL: "Excel",
}


@runtime_checkable
class DocumentRenderer(Protocol):
    """一种模板格式的渲染器：模板 + 一份行上下文 → 一份成品字节。"""

    @property
    def template_format(self) -> TemplateFormat:
        """本渲染器负责的模板格式。"""

    def extract_variables(self, template_path: Path) -> set[str]:
        """返回模板中引用、且需由数据表提供的占位符名集合。"""

    def render_document(
        self,
        template_path: Path,
        context: dict[str, Any],
        output_path: Path,
    ) -> None:
        """按上下文把模板渲染成 ``output_path``；失败时抛出带行号信息的异常。"""


class UnsupportedTemplateFormatError(ValueError):
    """模板后缀不在受支持范围内。"""

    def __init__(self, suffix: str, supported: tuple[str, ...]) -> None:
        self.suffix = suffix
        self.supported = supported
        readable = "、".join(supported)
        msg = f"不支持的模板格式「{suffix}」，当前仅支持 {readable}。"
        super().__init__(msg)


class RendererRegistry:
    """按 :class:`TemplateFormat` 持有渲染器；同一格式重复登记以后登记者为准。"""

    def __init__(self, renderers: tuple[DocumentRenderer, ...] = ()) -> None:
        self._renderers: dict[TemplateFormat, DocumentRenderer] = {}
        for renderer in renderers:
            self.register(renderer)

    def register(self, renderer: DocumentRenderer) -> None:
        """登记（或替换）一种格式的渲染器。"""
        self._renderers[renderer.template_format] = renderer

    def resolve(self, template_path: str | Path) -> DocumentRenderer:
        """按模板路径后缀取渲染器；后缀不受支持时抛出 :class:`UnsupportedTemplateFormatError`。"""
        suffix = Path(template_path).suffix
        template_format = TemplateFormat.from_suffix(suffix)
        if template_format is None:
            raise UnsupportedTemplateFormatError(suffix, TemplateFormat.all_suffixes())
        renderer = self._renderers.get(template_format)
        if renderer is None:
            raise UnsupportedTemplateFormatError(
                suffix,
                tuple(member.value for member in self._renderers),
            )
        return renderer

    def resolve_or_none(self, template_path: str | Path) -> DocumentRenderer | None:
        """与 :meth:`resolve` 相同，但不受支持时返回 ``None``（用于探测而非报错）。"""
        try:
            return self.resolve(template_path)
        except UnsupportedTemplateFormatError:
            return None

    def supported_suffixes(self) -> tuple[str, ...]:
        """已登记格式的后缀，供模板路径白名单使用。"""
        return tuple(member.value for member in self._renderers)

    def __contains__(self, template_format: object) -> bool:
        return template_format in self._renderers


__all__ = [
    "DocumentRenderer",
    "RendererRegistry",
    "TemplateFormat",
    "UnsupportedTemplateFormatError",
]
