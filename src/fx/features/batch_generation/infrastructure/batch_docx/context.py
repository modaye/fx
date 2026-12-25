"""一行数据 → docxtpl 渲染上下文。

负责缺失值归一、子文档列物化、内嵌图片列绑定与表格空白行清理关键字解析；
子文档与图片都只在列名出现于主模板未声明占位符集合时才参与，避免未使用的列拖垮整行。
"""

from __future__ import annotations

import math
from pathlib import Path
from typing import Any

import pandas as pd
from loguru import logger

from fx.domain.template_generation import (
    OUTPUT_FILENAME_COLUMNS,
    TABLE_ROW_KEYWORDS_COLUMN,
    TEMPLATE_FILE_COLUMNS,
    image_column_candidates,
)
from fx.features.batch_generation.infrastructure.batch_docx.paths import materialize_template_path_outcome
from fx.core.vfs.service import VirtualFsService

_WORD_SUFFIXES = {".docx", ".doc"}
_IMAGE_SUFFIXES = {".png", ".jpg", ".jpeg", ".gif", ".bmp", ".webp"}


def row_context(series: pd.Series) -> dict[str, Any]:
    """把一行变成模板上下文。缺失值整列换成空串，不再逐个判断。"""
    if series.empty:
        return {}
    filled = series.where(series.notna(), "")
    raw = filled.to_dict()
    if all(isinstance(key, str) for key in raw):
        return raw
    return {str(key): value for key, value in raw.items()}


def parse_table_row_keywords(raw: Any) -> list[str]:
    """解析「需清空行表格所带字符」列的逗号分隔关键字。"""
    if raw is None:
        return []
    if isinstance(raw, float) and math.isnan(raw):
        return []
    text = str(raw).strip()
    if not text:
        return []
    return [kw.strip() for kw in text.split(",") if kw.strip()]


def reserved_subdoc_skip_keys(
    template_column: str,
    output_filename_column: str | None,
) -> frozenset[str]:
    """
    不参与「子文档」探测的列名（模板路径、输出路径、后处理配置等）。

    与 py-tplx 思路一致：避免将「模板文件」列单元格内的 .docx 路径误作子文档嵌入选项。
    """
    skip: set[str] = {TABLE_ROW_KEYWORDS_COLUMN, str(template_column)}
    if output_filename_column:
        skip.add(str(output_filename_column))
    skip.update(str(n) for n in TEMPLATE_FILE_COLUMNS)
    skip.update(str(n) for n in OUTPUT_FILENAME_COLUMNS)
    return frozenset(skip)


def collect_subdoc_paths(
    context: dict[str, Any],
    vfs: VirtualFsService,
    data_parent_id: str,
    workspace_root: Path,
    ephemeral: list[Path],
    skip_keys: frozenset[str],
    *,
    subdoc_column_allowlist: frozenset[str] | None = None,
) -> dict[str, Path]:
    """
    扫描上下文中可能指向 .doc/.docx 的列，物化到工作空间缓存目录下的本机路径。

    :func:`fx.services.template_engine.subdocuments.apply_subdocuments` 仅用
    ``workspace_root`` 解析字符串，无法识别纯 VFS 路径；
    故此处返回的 Path 由调用方写回 ``context``（绝对路径字符串）后再渲染。

    ``subdoc_column_allowlist`` 若给定（通常为主模板 ``get_undeclared_template_variables`` 的
    结果），则**仅**对列名出现在该集合中的项尝试物化子文档路径。这样可避免：数据表中
    某列虽填写了 .docx 路径但主模板并未引用该占位符时，仍去打开损坏文件而导致整行失败。
    """
    out: dict[str, Path] = {}
    for k, v in context.items():
        key = str(k)
        if key in skip_keys:
            continue
        if subdoc_column_allowlist is not None and key not in subdoc_column_allowlist:
            continue
        if not isinstance(v, str) or not v.strip():
            continue
        if Path(v.strip()).suffix.lower() not in _WORD_SUFFIXES:
            continue
        mp_out = materialize_template_path_outcome(vfs, data_parent_id, workspace_root, v, ephemeral)
        mp = mp_out.path
        if mp is not None and mp.is_file():
            out[key] = mp
        elif mp_out.failure_reason:
            logger.warning(
                "batch_docx 子文档列未能物化: column={!r} cell={!r} vfs_node_id={} detail={}",
                key,
                (v.strip()[:500] + ("…" if len(v.strip()) > 500 else "")),
                mp_out.vfs_node_id or "-",
                mp_out.failure_reason,
            )
    return out


def image_fields_for_row(
    context: dict[str, Any],
    columns: list[str],
    workspace_root: Path,
) -> dict[str, Path]:
    """表头含「图片」的列中，把能落到磁盘的图片文件绑定为 ``InlineImage`` 来源。"""
    out: dict[str, Path] = {}
    for col in image_column_candidates(columns):
        val = context.get(col)
        if not val:
            continue
        p = _resolve_disk_media(workspace_root, str(val))
        if p is not None and p.is_file() and p.suffix.lower() in _IMAGE_SUFFIXES:
            out[str(col)] = p
    return out


def _resolve_disk_media(path_root: Path, raw: str) -> Path | None:
    text = raw.strip()
    if not text:
        return None
    p = Path(text)
    if p.is_absolute() and p.exists():
        return p
    c = path_root / text
    if c.exists():
        return c
    c2 = path_root / p.name
    if c2.exists():
        return c2
    return None


__all__ = [
    "collect_subdoc_paths",
    "image_fields_for_row",
    "parse_table_row_keywords",
    "reserved_subdoc_skip_keys",
    "row_context",
]
