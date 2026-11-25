"""Word 模板引擎门面：把预备缓存、子文档嵌套与生成后清洗编排成一次渲染。

职责已拆到本包其余模块：
- :mod:`~fx.services.template_engine.prepare` 读取并缓存模板 XML，每行复制一份文档；
- :mod:`~fx.services.template_engine.subdocuments` 嵌套数据表列指向的子文档；
- :mod:`~fx.services.template_engine.postprocess` 清洗空标题、空白行与空白页。

本模块只保留渲染编排与阶段日志，行为与 py-tplx 对齐。
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

from docx.shared import Mm
from docxtpl import InlineImage
from loguru import logger

from fx.services.template_engine.postprocess import apply_postprocess
from fx.services.template_engine.prepare import TemplatePreparer
from fx.services.template_engine.subdocuments import apply_subdocuments


class TemplateEngineService:
    """
    Word 模板引擎封装：变量渲染、内嵌图片、子文档、表格空白行清理与空标题段落收缩。

    与 py-tplx 行为对齐，便于数据表驱动批量生成。同一路径在本实例内只读取并整理一次 XML。
    每一行复制文档后，只把该行数据填进已经编译好的模板。空标题、空行和空白页在第一次保存前处理完。
    """

    def __init__(self) -> None:
        self._preparer = TemplatePreparer()

    def extract_variables(self, template_path: Path) -> set[str]:
        """返回主模板中 docxtpl 仍「未绑定」的占位符名集合。"""
        return self._preparer.extract_variables(template_path)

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
        """按上下文渲染一份 Word：内嵌图片 → 嵌套子文档 → 填模板 → 清洗 → 保存。"""
        tpl = self._preparer.open(template_path)
        subdoc_names = sorted(subdoc_fields or ())
        image_names = sorted((image_fields or {}).keys())
        phase = "init"

        logger.debug(
            "模板渲染开始: template={} subdoc_fields={} image_fields={} table_row_keywords={}",
            template_path,
            subdoc_names,
            image_names,
            table_row_keywords or [],
        )

        try:
            phase = "inline_images"
            if image_fields:
                for field_name, img_path in image_fields.items():
                    if img_path.exists():
                        context[field_name] = InlineImage(tpl, str(img_path), width=Mm(50))
                    else:
                        logger.warning(
                            "模板渲染跳过缺失图片: field={!r} path={}",
                            field_name,
                            img_path,
                        )

            phase = "subdocuments"
            apply_subdocuments(tpl, context, subdoc_fields or set(), workspace_root)

            output_path.parent.mkdir(parents=True, exist_ok=True)
            phase = "docxtpl_render"
            tpl.render(context)
            phase = "postprocess"
            keywords = table_row_keywords or []
            apply_postprocess(tpl.docx, keywords)
            phase = "save"
            tpl.save(str(output_path))
        except Exception as exc:
            logger.exception(
                "模板渲染失败: template={} phase={} subdoc_fields={} image_fields={} "
                "error={}: {}",
                template_path,
                phase,
                subdoc_names,
                image_names,
                type(exc).__name__,
                exc,
            )
            raise


__all__ = ["TemplateEngineService"]
