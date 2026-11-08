"""Word（.docx）渲染器：把 :class:`TemplateEngineService` 适配成格式无关的渲染协议。

批量生成只通过 :class:`~fx.services.template_engine.base.DocumentRenderer` 调用渲染，
Word 专属的子文档、内嵌图片、表格空白行清理等参数在这里收拢，不污染上层编排。
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

from fx.services.template_engine.base import TemplateFormat
from fx.services.template_engine.service import TemplateEngineService


class WordRenderer:
    """
    .docx 模板渲染器。

    ``render_document`` 的 ``context`` 中的值已经由调用方完成子文档物化与图片路径解析；
    本类只负责把附加参数（子文档列名、图片字段、表格清理关键字）传给 Word 引擎。
    """

    def __init__(self, engine: TemplateEngineService | None = None) -> None:
        self._engine = engine or TemplateEngineService()

    @property
    def template_format(self) -> TemplateFormat:
        return TemplateFormat.WORD

    @property
    def engine(self) -> TemplateEngineService:
        """底层 Word 引擎，供需要子文档/图片等 Word 专属能力的调用方直接使用。"""
        return self._engine

    def extract_variables(self, template_path: Path) -> set[str]:
        """返回 docxtpl 仍未绑定的占位符名集合。"""
        return self._engine.extract_variables(template_path)

    def render_document(
        self,
        template_path: Path,
        context: dict[str, Any],
        output_path: Path,
        image_fields: dict[str, Path] | None = None,
        subdoc_fields: set[str] | None = None,
        workspace_root: Path | None = None,
        table_row_keywords: list[str] | None = None,
    ) -> None:
        """渲染一份 Word；参数语义与 :meth:`TemplateEngineService.render_document` 一致。"""
        self._engine.render_document(
            template_path,
            context,
            output_path,
            image_fields=image_fields,
            subdoc_fields=subdoc_fields,
            workspace_root=workspace_root,
            table_row_keywords=table_row_keywords,
        )


__all__ = ["WordRenderer"]
