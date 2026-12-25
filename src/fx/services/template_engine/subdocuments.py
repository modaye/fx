"""子文档列的解析与嵌套：把数据表单元格指向的 .docx 嵌进主模板。

批量生成会把子文档物化成临时副本，所以这里的用户可读说明只回显工作区相对路径，
绝不泄露临时目录。docxcompose 合并子文档时分节不兼容会抛出 ``IndexError``，
需要翻译成能指导用户改文档的报错。
"""

from __future__ import annotations

from pathlib import Path
from typing import Any
from zipfile import BadZipFile

from docx import Document
from docx.opc.exceptions import PackageNotFoundError
from docxtpl import DocxTemplate
from loguru import logger

from fx.features.document_ops.infrastructure.docx_numbering_fix import prepare_doc

# 批量 Word 物化子文档时使用的缓存目录片段（不在面向用户的错误信息中暴露完整路径）。
_BATCH_DOCX_CACHE_DIR_MARKER = ".fx-cache/batch-docx"


def subdoc_user_facing_reference(raw_value: str, workspace_root: Path | None) -> str:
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


def subdoc_section_counts(tpl: DocxTemplate, subdoc_path: Path) -> tuple[int, int]:
    """返回主模板与子文档的 section 数量，供合并失败时写入日志。"""
    try:
        master_count = len(tpl.get_docx().sections)
    except Exception:  # noqa: BLE001
        master_count = -1
    try:
        subdoc_count = len(Document(str(subdoc_path)).sections)
    except Exception:  # noqa: BLE001
        subdoc_count = -1
    return master_count, subdoc_count


def format_subdoc_section_mismatch_detail(master_sections: int, subdoc_sections: int) -> str:
    """将分节数量不兼容场景格式化为日志可读说明。"""
    if master_sections < 0 or subdoc_sections < 0:
        return "无法读取主模板或子文档的 section 数量"
    first_new_section_idx = master_sections - subdoc_sections
    if first_new_section_idx < 0:
        return (
            f"子文档 section 数（{subdoc_sections}）多于主模板（{master_sections}），"
            f"docxcompose 计算 first_new_section_idx={first_new_section_idx} 越界"
        )
    if first_new_section_idx >= master_sections:
        return (
            f"主模板 section 数={master_sections}，子文档 section 数={subdoc_sections}，"
            f"first_new_section_idx={first_new_section_idx} 超出主模板范围"
        )
    return (
        f"主模板 section 数={master_sections}，子文档 section 数={subdoc_sections}，"
        f"first_new_section_idx={first_new_section_idx}"
    )


def resolve_subdoc_path(
    raw_value: str,
    workspace_root: Path | None,
) -> Path | None:
    """把单元格里的路径解析成本地可读的 .docx；无法解析时返回 ``None``（该列跳过嵌套）。"""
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


def apply_subdocuments(
    tpl: DocxTemplate,
    context: dict[str, Any],
    subdoc_fields: set[str],
    workspace_root: Path | None,
) -> None:
    """把 ``subdoc_fields`` 各列的 Word 文档嵌进主模板，并把上下文值换成 docxtpl 的 Subdoc。"""
    for field_name in subdoc_fields:
        raw_value = context.get(field_name)
        if not isinstance(raw_value, str):
            continue
        subdoc_path = resolve_subdoc_path(raw_value, workspace_root)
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
            ref = subdoc_user_facing_reference(raw_value, workspace_root)
            ref_clause = f"（{ref}）" if ref else ""
            raise ValueError(
                f"子文档列「{field_name}」无法打开{ref_clause}："
                f"文件损坏、被截断或不是有效 .docx。",
            ) from exc
        try:
            master_sections, subdoc_sections = subdoc_section_counts(tpl, subdoc_path)
            context[field_name] = tpl.new_subdoc(str(subdoc_path))
        except IndexError as exc:
            section_detail = format_subdoc_section_mismatch_detail(
                master_sections,
                subdoc_sections,
            )
            logger.exception(
                "子文档合并失败（docxcompose fix_section_types）: column={!r} path={} "
                "{};底层错误: {}: {}",
                field_name,
                subdoc_path,
                section_detail,
                type(exc).__name__,
                exc,
            )
            ref = subdoc_user_facing_reference(raw_value, workspace_root)
            ref_clause = f"（{ref}）" if ref else ""
            raise ValueError(
                f"子文档列「{field_name}」无法嵌入{ref_clause}："
                f"子文档分节设置与主模板不兼容，请检查 Word 分节符或合并为单节文档后重试。",
            ) from exc


__all__ = [
    "apply_subdocuments",
    "format_subdoc_section_mismatch_detail",
    "resolve_subdoc_path",
    "subdoc_section_counts",
    "subdoc_user_facing_reference",
]
