"""docxtpl 模板渲染与生成后文档清理（自 py-tplx ``TemplateEngineService`` 迁移）。"""

from __future__ import annotations

import re
from pathlib import Path
from typing import Any
from zipfile import BadZipFile

from docx import Document
from docx.opc.exceptions import PackageNotFoundError
from docx.oxml.ns import qn
from docx.shared import Mm
from docx.table import Table
from docx.text.paragraph import Paragraph
from docxtpl import DocxTemplate, InlineImage
from loguru import logger

from fx.services.docx_numbering_fix import prepare_doc
from fx.services.docxcompose_patch import ensure_docxcompose_section_fix

ensure_docxcompose_section_fix()

# 批量 Word 物化子文档时使用的缓存目录片段（不在面向用户的错误信息中暴露完整路径）。
_BATCH_DOCX_CACHE_DIR_MARKER = ".fx-cache/batch-docx"


def _subdoc_user_facing_reference(raw_value: str, workspace_root: Path | None) -> str:
    """
    将上下文中子文档路径转为适合展示给用户的简短说明。

    批量生成会把 VFS/相对路径物化到 ``.fx-cache/batch-docx`` 下的临时副本；此类路径
    不直接向用户展示，以免泄露冗长的本机绝对路径。
    """
    text = raw_value.strip()
    if not text:
        return ""
    norm_lower = text.replace("\\", "/").lower()
    if _BATCH_DOCX_CACHE_DIR_MARKER in norm_lower:
        return "数据表中该列所指向的子文档"
    name_lower = Path(text).name.lower()
    if name_lower.startswith("fx-tpl-") or name_lower.startswith("fx-out-"):
        return "数据表中该列所指向的子文档"
    if workspace_root is not None:
        try:
            p = Path(text)
            resolved = p.resolve() if p.is_absolute() else (workspace_root / text).resolve()
            rel = resolved.relative_to(workspace_root.resolve())
            return str(rel).replace("\\", "/")
        except ValueError:
            pass
    if len(text) > 120:
        return text[:120] + "…"
    return text


def remove_empty_table_rows(doc, table_keywords):
    """
    删除表格中的空白行（只处理包含特定关键词的表格）
    :param doc: Word文档对象
    :param table_keywords: 需要处理的表格关键词列表
    """
    # 如果没有提供关键词，则直接返回
    if not table_keywords:
        return

    # 遍历文档中的所有表格
    for table in doc.tables:
        # 标记表格是否包含关键词
        table_contains_keyword = False

        # 遍历表格的每一行
        for row in table.rows:
            # 遍历行中的每个单元格
            for cell in row.cells:
                # 安全处理单元格文本（处理None值）
                cell_text = cell.text.strip() if cell.text is not None else ""

                # 检查单元格文本是否包含任何关键词
                for keyword in table_keywords:
                    if keyword in cell_text:
                        # 找到关键词，标记并跳出内层循环
                        table_contains_keyword = True
                        break
                # 如果已找到关键词，跳出单元格循环
                if table_contains_keyword:
                    break
            # 如果已找到关键词，跳出行循环
            if table_contains_keyword:
                break

        # 如果表格不包含关键词，跳过处理
        if not table_contains_keyword:
            continue

        # 倒序遍历表格行（从最后一行开始，避免索引变化问题）
        for row_idx in reversed(range(len(table.rows))):
            # 获取当前行
            row = table.rows[row_idx]
            # 检查行中所有单元格是否都为空
            if all((cell.text.strip() if cell.text else "") == "" for cell in row.cells):
                try:
                    # 从表格XML结构中删除该行
                    table._tbl.remove(row._tr)
                except (KeyError, AttributeError):
                    # 如果行已被删除则跳过（避免重复删除错误）
                    continue

class TemplateEngineService:
    """
    Word 模板引擎封装：变量渲染、内嵌图片、子文档、表格空白行清理与空标题段落收缩。

    与 py-tplx 行为对齐，便于数据表驱动批量生成。
    """

    def extract_variables(self, template_path: Path) -> set[str]:
        """
        返回主模板中 docxtpl 仍「未绑定」的占位符名集合（与 ``get_undeclared_template_variables`` 一致）。

        批量生成服务据此判断哪些数据列可能作为子文档 / 图片等需预处理的字段，避免对未在
        模板中出现的列做子文档打开等操作。
        """
        tpl = DocxTemplate(str(template_path))
        return tpl.get_undeclared_template_variables()

    def validate_template(self, template_path: Path) -> dict[str, Any]:
        errors: list[str] = []
        variables: set[str] = set()
        try:
            tpl = DocxTemplate(str(template_path))
            variables = tpl.get_undeclared_template_variables()
        except Exception as e:  # noqa: BLE001
            errors.append(f"模板解析失败: {e}")
        return {
            "variables": sorted(variables),
            "errors": errors,
            "is_valid": len(errors) == 0,
        }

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
        tpl = DocxTemplate(str(template_path))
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
            self._apply_subdocuments(tpl, context, subdoc_fields or set(), workspace_root)

            output_path.parent.mkdir(parents=True, exist_ok=True)
            phase = "docxtpl_render"
            tpl.render(context)
            phase = "table_cleanup"
            remove_empty_table_rows(tpl.docx, table_row_keywords or [])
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

    def _apply_subdocuments(
        self,
        tpl: DocxTemplate,
        context: dict[str, Any],
        subdoc_fields: set[str],
        workspace_root: Path | None,
    ) -> None:
        for field_name in subdoc_fields:
            raw_value = context.get(field_name)
            if not isinstance(raw_value, str):
                continue
            subdoc_path = self._resolve_subdoc_path(raw_value, workspace_root)
            if subdoc_path is None:
                continue
            try:
                subdoc_path = prepare_doc(str(subdoc_path))
            except (PackageNotFoundError, BadZipFile, OSError) as exc:
                logger.warning(
                    "子文档打开失败: column={!r} path={} error={}",
                    field_name,
                    subdoc_path,
                    exc,
                )
                ref = _subdoc_user_facing_reference(raw_value, workspace_root)
                ref_clause = f"（{ref}）" if ref else ""
                raise ValueError(
                    f"子文档列「{field_name}」无法打开{ref_clause}："
                    f"文件损坏、被截断或不是有效 .docx。",
                ) from exc
            try:
                context[field_name] = tpl.new_subdoc(str(subdoc_path))
            except IndexError as exc:
                logger.exception(
                    "子文档合并失败（节属性不兼容）: column={!r} path={}",
                    field_name,
                    subdoc_path,
                )
                ref = _subdoc_user_facing_reference(raw_value, workspace_root)
                ref_clause = f"（{ref}）" if ref else ""
                raise ValueError(
                    f"子文档列「{field_name}」无法嵌入{ref_clause}："
                    f"子文档分节设置与主模板不兼容，请检查 Word 分节符或合并为单节文档后重试。",
                ) from exc

    def _resolve_subdoc_path(
        self,
        raw_value: str,
        workspace_root: Path | None,
    ) -> Path | None:
        text = raw_value.strip()
        if not text:
            return None
        path = Path(text)
        if path.suffix.lower() not in {".docx", ".doc"}:
            return None
        if path.is_absolute() and path.exists():
            return path
        if workspace_root is None:
            return None
        candidate = workspace_root / path
        if candidate.exists():
            return candidate
        fallback = workspace_root / path.name
        if fallback.exists():
            return fallback
        return None

    def _postprocess_document(
        self,
        output_path: Path,
        table_row_keywords: list[str],
    ) -> None:
        doc = Document(str(output_path))
        changed = False
        if table_row_keywords:
            changed = self._remove_empty_table_rows(doc, table_row_keywords) or changed
        changed = self._remove_empty_headings(doc) or changed
        changed = self._collapse_extra_empty_paragraphs(doc) or changed
        if changed:
            doc.save(str(output_path))

    def _remove_empty_table_rows(self, doc: Document, keywords: list[str]) -> bool:
        """
        删除「整行各单元格均为空白」的表格行。

        配置列中的关键字**不再**用于「含该子串则删整行」（否则会误删仍带说明/占位文字的指示行）。
        关键字仅用于**圈定要清理的表格**：若某表任一单元格曾出现任一关键字，则对该表删除全空行；
        若渲染后文档中已无任何关键字，则回退为对**所有**表格执行全空行删除（与开启该能力时的预期一致）。
        """
        if not keywords:
            return False
        kws = [k.strip() for k in keywords if k and str(k).strip()]
        if not kws:
            return False
        tables = list(doc.tables)
        if not tables:
            return False
        matched = [t for t in tables if self._table_contains_any_keyword(t, kws)]
        targets = matched if matched else tables
        changed = False
        for table in targets:
            rows_to_remove: list[Any] = []
            for row in table.rows:
                if self._table_row_is_all_cells_empty(row):
                    rows_to_remove.append(row._tr)
            for row_element in rows_to_remove:
                row_element.getparent().remove(row_element)
                changed = True
        return changed

    @staticmethod
    def _table_contains_any_keyword(table: Table, keywords: list[str]) -> bool:
        """表格内是否存在任一关键字子串（用于限定清理范围）。"""
        for row in table.rows:
            for cell in row.cells:
                text = cell.text or ""
                if any(k and k in text for k in keywords):
                    return True
        return False

    @staticmethod
    def _table_row_is_all_cells_empty(row: Any) -> bool:
        """行内每个单元格均无可见文本（合并单元格在 python-docx 中可能重复出现，逐格检查即可）。"""
        for cell in row.cells:
            if (cell.text or "").strip():
                return False
        return True

    def _remove_empty_headings(self, doc: Document) -> bool:
        changed = False
        paragraphs_to_remove = [
            paragraph
            for paragraph in doc.paragraphs
            if self._is_heading_paragraph(paragraph)
            and (self._is_empty_paragraph(paragraph) or self._is_only_number_paragraph(paragraph))
        ]
        for paragraph in paragraphs_to_remove:
            self._remove_paragraph(paragraph)
            changed = True

        for table in doc.tables:
            for row in table.rows:
                for cell in row.cells:
                    cell_paragraphs = list(cell.paragraphs)
                    for paragraph in cell_paragraphs:
                        if not self._is_heading_paragraph(paragraph):
                            continue
                        if not (
                            self._is_empty_paragraph(paragraph) or self._is_only_number_paragraph(paragraph)
                        ):
                            continue
                        self._remove_paragraph(paragraph)
                        changed = True
        return changed

    def _collapse_extra_empty_paragraphs(self, doc: Document, max_empty: int = 3) -> bool:
        """
        压缩连续空白段落：每一段连续空行中**最多保留** ``max_empty`` 行空白行。

        ``max_empty=0`` 时删除所有连续空白段落；``max_empty=3`` 时若连续出现 5 个空段则保留前 3 个、删后 2 个。
        非空白内容会重置当前连续空行计数。
        """
        body = doc.element.body
        kept_elements: list[Any] = []
        kept_empty_in_run = 0
        changed = False

        for element in list(body):
            if element.tag == qn("w:p"):
                paragraph = Paragraph(element, doc)
                if self._is_empty_paragraph(paragraph):
                    if kept_empty_in_run < max_empty:
                        kept_elements.append(element)
                        kept_empty_in_run += 1
                    else:
                        changed = True
                    continue
                kept_empty_in_run = 0
                kept_elements.append(element)
                continue
            kept_elements.append(element)
            kept_empty_in_run = 0

        if not changed:
            return False

        for element in list(body):
            body.remove(element)
        for element in kept_elements:
            body.append(element)
        return True

    @staticmethod
    def _remove_paragraph(paragraph: Paragraph) -> None:
        element = paragraph._element
        parent = element.getparent()
        if parent is not None:
            parent.remove(element)

    def _is_heading_paragraph(self, paragraph: Paragraph) -> bool:
        style = getattr(paragraph, "style", None)
        while style is not None:
            style_name = getattr(style, "name", "")
            if style_name:
                lower_name = str(style_name).lower()
                if "heading" in lower_name or "标题" in lower_name:
                    return True
            style = getattr(style, "base_style", None)

        for style_element in paragraph._element.xpath(".//w:pStyle"):
            value = style_element.get(qn("w:val"))
            if value and ("Heading" in value or "标题" in value):
                return True

        return bool(paragraph._element.xpath(".//w:outlineLvl"))

    def _is_empty_paragraph(self, paragraph: Paragraph) -> bool:
        if self._has_page_break_in_paragraph(paragraph):
            return False
        return not paragraph.text.strip()

    @staticmethod
    def _has_page_break_in_paragraph(paragraph: Paragraph) -> bool:
        for run in paragraph.runs:
            for element in run._element:
                if element.tag == qn("w:br") and element.get(qn("w:type")) == "page":
                    return True
        return False

    @staticmethod
    def _is_only_number_paragraph(paragraph: Paragraph) -> bool:
        text = paragraph.text.strip()
        if not text:
            return True
        patterns = [
            r"^[0-9]+[\.、．].*$",
            r"^[一二三四五六七八九十百千万]+[\.、．].*$",
            r"^[(（][0-9]+[)）].*$",
            r"^[A-Za-z][\.、．].*$",
            r"^第[一二三四五六七八九十0-9]+[章节条款项条节].*$",
            r"^[0-9]+\.[0-9]+.*$",
            r"^[0-9]+\.[0-9]+\.[0-9]+.*$",
        ]
        for pattern in patterns:
            if not re.match(pattern, text):
                continue
            cleaned = re.sub(
                r"^[0-9一二三四五六七八九十百千万A-Za-z第章节条款项条节\.、．()（）\s]+",
                "",
                text,
            ).strip()
            if not cleaned:
                return True
            if cleaned in {".", "、", "．", ":", "：", ";", "；"}:
                return True
            if re.match(r"^[^\w\u4e00-\u9fff]+$", cleaned):
                return True
        return False


__all__ = ["TemplateEngineService"]
