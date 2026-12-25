"""生成结果的落盘位置与文件名：命名规则解析、冲突策略写入 VFS、生成前重名预检。"""

from __future__ import annotations

import re
from pathlib import Path
from typing import Any

import pandas as pd

from fx.domain.template_generation import (
    DEFAULT_OUTPUT_NAME_RULE,
    align_output_suffix,
    parse_output_relative_path,
)
from fx.domain.windows_filename import sanitize_windows_filename
from fx.features.batch_generation.infrastructure.batch_docx.context import row_context
from fx.features.batch_generation.infrastructure.batch_docx.paths import (
    materialize_template_path,
    resolve_folder_chain_readonly,
)
from fx.core.vfs.service import ROOT_NODE_ID, VirtualFsService


def build_output_name(
    rule: str,
    row_data: dict[str, Any],
    row_index: int,
    template_stem: str,
    suffix: str = ".docx",
) -> str:
    """默认文件名规则（含 {{行号}}、{{模板名}}、{{列名}}），并按 ``suffix`` 对齐扩展名。"""
    name = rule.replace("{{行号}}", str(row_index + 1).zfill(3))
    name = name.replace("{{模板名}}", template_stem)

    def replace_column(match: re.Match[str]) -> str:
        key = match.group(1).strip()
        if key not in row_data:
            return match.group(0)
        return str(row_data[key])

    name = re.sub(r"\{\{([^{}]+)\}\}", replace_column, name)
    name = align_output_suffix(name, suffix)
    return sanitize_windows_filename(name, fallback=f"未命名{suffix}")


def output_parent_for_relative_dirs(output_parent_id: str, rel_dirs: list[str]) -> str:
    """
    保存文件名含目录段时，按虚拟根目录解析；仅文件名仍落在默认输出父目录。

    用户在数据表中配置的 ``data/template/a.docx`` 通常是从树顶层写起，而不是从数据文件所在
    ``data`` 目录再追加一层 ``data``。
    """
    return ROOT_NODE_ID if rel_dirs else output_parent_id


def derive_rel_dirs_and_fname(
    df: pd.DataFrame,
    row_index: int,
    template_stem: str,
    ctx: dict[str, Any],
    output_filename_column: str | None,
    name_rule: str,
    suffix: str = ".docx",
) -> tuple[list[str], str]:
    """
    由行上下文推导落盘的相对目录与文件名。

    ``保存文件名`` 列存在但单元格非法时抛出 ``ValueError``（与 ``parse_output_relative_path`` 一致）。
    ``suffix`` 决定最终文件的扩展名（默认 Word），与模板格式保持一致。
    """
    if output_filename_column and str(output_filename_column) in df.columns:
        raw_name = ctx.get(output_filename_column, "")
        raw_str = "" if raw_name is None else str(raw_name).strip()
        if raw_str:
            rel_dirs, out_fname = parse_output_relative_path(raw_str, suffix)
        else:
            rel_dirs, out_fname = [], build_output_name(
                name_rule, ctx, row_index, template_stem, suffix
            )
    else:
        rel_dirs, out_fname = [], build_output_name(
            name_rule, ctx, row_index, template_stem, suffix
        )
    return rel_dirs, align_output_suffix(out_fname.strip(), suffix)


def put_generated_file(
    vfs: VirtualFsService,
    parent_id: str,
    relative_dirs: list[str],
    filename: str,
    data: bytes,
    conflict: str,
) -> tuple[str | None, str | None]:
    """
    在 ``parent_id/relative_dirs`` 下落盘生成结果（Word 或 Excel，由文件名后缀决定）。

    返回 ``(node_id, None)`` 成功；``(None, 'skip')`` 跳过；失败抛 ``VirtualFsError`` 或返回错误由上层捕获。
    """
    folder_id = vfs.ensure_folder_chain(parent_id, relative_dirs)
    fname = filename.strip()

    existing = vfs.find_child_file_by_name(folder_id, fname)
    if existing is not None:
        if conflict == "skip":
            return None, "skip"
        if conflict == "overwrite":
            vfs.write_file_bytes(existing.id, data)
            return existing.id, None
        fname = vfs.suggest_unique_file_name(folder_id, fname)

    dto = vfs.create_file(folder_id, fname, data)
    return dto.id, None


def planned_output_collides_existing_file(
    vfs: VirtualFsService,
    workspace_root: Path,
    *,
    data_node_id: str,
    df: pd.DataFrame,
    row_indices: list[int],
    template_column: str,
    output_filename_column: str | None,
    output_parent_id: str,
    name_rule: str = DEFAULT_OUTPUT_NAME_RULE,
) -> bool:
    """
    预检：按与批量生成相同的规则解析每行目标路径，若**任意一行**在最终文件夹下已存在同名文件则返回 True。

    输出后缀按每行的模板格式推导；模板无法物化或输出路径非法的行跳过（由运行期任务报错）。
    """
    data_node = vfs.get(data_node_id)
    if data_node is None:
        return False
    data_parent_id = data_node.parent_id or ROOT_NODE_ID
    wr = workspace_root.resolve()

    for row_index in row_indices:
        ephemeral: list[Path] = []
        try:
            row = df.iloc[row_index]
            ctx = row_context(row)
            tpl_raw = ctx.get(template_column)
            tpl_path = materialize_template_path(
                vfs,
                data_parent_id,
                wr,
                str(tpl_raw or ""),
                ephemeral,
            )
            if tpl_path is None or not tpl_path.is_file():
                continue
            try:
                rel_dirs, fname = derive_rel_dirs_and_fname(
                    df,
                    row_index,
                    tpl_path.stem,
                    ctx,
                    output_filename_column,
                    name_rule,
                    tpl_path.suffix,
                )
            except ValueError:
                continue

            base_parent_id = output_parent_for_relative_dirs(output_parent_id, rel_dirs)
            if rel_dirs:
                folder_id = resolve_folder_chain_readonly(vfs, base_parent_id, rel_dirs)
            else:
                folder_id = base_parent_id
            if folder_id is None:
                continue
            if vfs.find_child_file_by_name(folder_id, fname) is not None:
                return True
        finally:
            for p in ephemeral:
                try:
                    p.unlink(missing_ok=True)
                except OSError:
                    pass
    return False


__all__ = [
    "build_output_name",
    "derive_rel_dirs_and_fname",
    "output_parent_for_relative_dirs",
    "planned_output_collides_existing_file",
    "put_generated_file",
]
