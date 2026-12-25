"""一行数据渲染成 docx 字节。

主模板物化与占位符探测按模板路径缓存，整批复用；模板副本的所有权从行级临时列表
转移到批级列表，由 :meth:`BatchDocxRowRenderer.close` 在整批结束后删除。
"""

from __future__ import annotations

import uuid
from dataclasses import dataclass
from pathlib import Path
from typing import Any
from zipfile import BadZipFile

import pandas as pd
from docx.opc.exceptions import PackageNotFoundError
from loguru import logger

from fx.domain.template_generation import TABLE_ROW_KEYWORDS_COLUMN
from fx.features.batch_generation.infrastructure.batch_docx.context import (
    collect_subdoc_paths,
    image_fields_for_row,
    parse_table_row_keywords,
    reserved_subdoc_skip_keys,
    row_context,
)
from fx.features.batch_generation.infrastructure.batch_docx.paths import (
    TemplateMaterialization,
    materialize_template_path_outcome,
)
from fx.services.template_engine.base import (
    DocumentRenderer,
    RendererRegistry,
    TemplateFormat,
)
from fx.core.vfs.service import VirtualFsService


@dataclass(frozen=True)
class RenderedRow:
    """渲染结果：``context`` 已写回子文档本机路径供命名使用，``content`` 为落盘字节。"""

    context: dict[str, Any]
    template_stem: str
    content: bytes
    template_format: TemplateFormat
    """本行所用模板的格式，决定输出文件扩展名。"""


class BatchDocxRowRenderer:
    """把一行表格数据交给模板引擎渲染，负责模板、子文档与图片的物化。"""

    def __init__(
        self,
        registry: RendererRegistry,
        workspace_root: Path,
        cache_dir: Path,
    ) -> None:
        self._registry = registry
        self._workspace_root = workspace_root
        self._cache_dir = cache_dir
        # 同一模板路径只物化一次，避免每一行都把整份 docx 再复制一遍。
        self._template_cache: dict[str, TemplateMaterialization] = {}
        self._variables_cache: dict[str, frozenset[str]] = {}
        self._shared_template_files: list[Path] = []

    def close(self) -> None:
        """删除整批共享的主模板副本；行级临时文件仍由调用方按行清理。"""
        for path in self._shared_template_files:
            _unlink(path)

    def render(
        self,
        vfs: VirtualFsService,
        *,
        data_node_id: str,
        data_parent_id: str,
        row_index: int,
        row: pd.Series,
        columns: list[str],
        template_column: str,
        output_filename_column: str | None,
        ephemeral: list[Path],
    ) -> RenderedRow:
        """渲染单行。失败时抛出带「第 N 行」前缀的 ``ValueError``/``RuntimeError``。"""
        ctx = row_context(row)
        tpl_raw = ctx.get(template_column)
        tpl_out = self._materialize(
            vfs,
            data_parent_id=data_parent_id,
            tpl_raw=tpl_raw,
            ephemeral=ephemeral,
        )
        tpl_path = tpl_out.path
        if tpl_path is None or not tpl_path.is_file():
            raise self._template_unavailable(
                tpl_out,
                tpl_raw=tpl_raw,
                data_node_id=data_node_id,
                row_index=row_index,
            ) from None

        logger.debug(
            "batch_docx 行开始渲染: row_1based={} data_node_id={} vfs_tpl_node_id={} "
            "tpl_display_name={!r} local_path={}",
            row_index + 1,
            data_node_id,
            tpl_out.vfs_node_id or "-",
            tpl_out.resolved_display_name or tpl_path.name,
            tpl_path,
        )

        tpl_undeclared = self._undeclared_variables(tpl_path, tpl_out, row_index=row_index)
        template_format = TemplateFormat.from_path(tpl_path) or TemplateFormat.WORD
        content = self._render_document(
            tpl_path,
            tpl_out,
            ctx,
            template_format,
            columns=columns,
            undeclared=tpl_undeclared,
            data_parent_id=data_parent_id,
            template_column=template_column,
            output_filename_column=output_filename_column,
            row_index=row_index,
            ephemeral=ephemeral,
            vfs=vfs,
        )
        return RenderedRow(
            context=ctx,
            template_stem=tpl_path.stem,
            content=content,
            template_format=template_format,
        )

    def _materialize(
        self,
        vfs: VirtualFsService,
        *,
        data_parent_id: str,
        tpl_raw: Any,
        ephemeral: list[Path],
    ) -> TemplateMaterialization:
        """按单元格原文缓存物化结果；VFS 副本交给批级列表保管，不再随行结束删除。"""
        key = str(tpl_raw or "").strip()
        cached = self._template_cache.get(key)
        if cached is not None:
            return cached
        out = materialize_template_path_outcome(
            vfs,
            data_parent_id,
            self._workspace_root,
            key,
            ephemeral,
        )
        self._template_cache[key] = out
        if out.path is not None and out.path in ephemeral:
            ephemeral.remove(out.path)
            self._shared_template_files.append(out.path)
        return out

    def _template_unavailable(
        self,
        tpl_out: TemplateMaterialization,
        *,
        tpl_raw: Any,
        data_node_id: str,
        row_index: int,
    ) -> ValueError:
        """记录「模板看得见但读不到」的排查日志，并返回面向用户的行级异常。"""
        row_no = row_index + 1
        log_parts = [f"第 {row_no} 行", f"数据表节点 data_node_id={data_node_id}"]
        if tpl_out.vfs_node_id:
            log_parts.append(f"模板 node_id={tpl_out.vfs_node_id}")
        if tpl_out.resolved_display_name:
            log_parts.append(f"模板文件名「{tpl_out.resolved_display_name}」")
        log_parts.append(f"单元格原文={tpl_raw!r}")
        log_parts.append(tpl_out.failure_reason or "模板不可用（物化路径为空或临时文件已丢失）")
        logger.warning("batch_docx 模板物化失败: {}", "；".join(log_parts))
        if tpl_out.resolved_display_name:
            return ValueError(
                f"第 {row_no} 行：找不到或无法读取主模板「{tpl_out.resolved_display_name}」。",
            )
        return ValueError(f"第 {row_no} 行：找不到或无法读取主模板。")

    def _undeclared_variables(
        self,
        tpl_path: Path,
        tpl_out: TemplateMaterialization,
        *,
        row_index: int,
    ) -> frozenset[str]:
        """取主模板的占位符集合，按本机路径缓存；解析失败转成行级 ``ValueError``。"""
        cache_key = str(tpl_path.resolve())
        cached = self._variables_cache.get(cache_key)
        if cached is not None:
            return cached
        template_format = TemplateFormat.from_path(tpl_path) or TemplateFormat.WORD
        try:
            renderer = self._registry.resolve(tpl_path)
            variables = frozenset(renderer.extract_variables(tpl_path))
        except (PackageNotFoundError, BadZipFile, OSError) as exc:
            row_no = row_index + 1
            log_parts = [f"第 {row_no} 行", f"主模板磁盘路径={tpl_path}"]
            if tpl_out.vfs_node_id:
                log_parts.append(f"主模板 VFS node_id={tpl_out.vfs_node_id}")
            if tpl_out.resolved_display_name:
                log_parts.append(f"主模板文件名「{tpl_out.resolved_display_name}」")
            log_msg = (
                f"主模板无法解析其中的占位符变量"
                f"（{template_format.suffix} 须为完整 OPC/ZIP），可能文件损坏或被截断。"
                f"{';'.join(log_parts)}。底层错误: {type(exc).__name__}: {exc}"
            )
            logger.warning("batch_docx 主模板变量解析失败: {}", log_msg)
            tpl_part = (
                f"「{tpl_out.resolved_display_name}」" if tpl_out.resolved_display_name else ""
            )
            raise ValueError(
                f"第 {row_no} 行：主模板{tpl_part}无法解析占位符（文件可能损坏或被截断）。",
            ) from exc
        self._variables_cache[cache_key] = variables
        return variables

    def _prepare_word_context(
        self,
        ctx: dict[str, Any],
        *,
        vfs: VirtualFsService,
        data_parent_id: str,
        columns: list[str],
        undeclared: frozenset[str],
        template_column: str,
        output_filename_column: str | None,
        ephemeral: list[Path],
    ) -> tuple[dict[str, Path], set[str]]:
        """
        Word 专属预处理：子文档物化与内嵌图片。

        两者都只在列名出现于模板未声明占位符集合时才参与，避免数据表中未使用的列
        因损坏路径拖垮整行。Excel 模板不走这里（无子文档/内嵌图片概念）。
        """
        sub_paths = collect_subdoc_paths(
            ctx,
            vfs,
            data_parent_id,
            self._workspace_root,
            ephemeral,
            reserved_subdoc_skip_keys(template_column, output_filename_column),
            subdoc_column_allowlist=undeclared,
        )
        for field_name, local_p in sub_paths.items():
            ctx[field_name] = str(local_p.resolve())

        images = {
            k: v
            for k, v in image_fields_for_row(ctx, columns, self._workspace_root).items()
            if k in undeclared
        }
        return images, set(sub_paths.keys())

    def _render_word_document(
        self,
        renderer: DocumentRenderer,
        tpl_path: Path,
        ctx: dict[str, Any],
        local_out: Path,
        *,
        image_fields: dict[str, Path],
        subdoc_fields: set[str],
    ) -> None:
        """调用 Word 渲染器，带上 Word 专属参数（图片、子文档、表格清理关键字）。"""
        renderer.render_document(
            tpl_path,
            ctx,
            local_out,
            image_fields=image_fields or None,
            subdoc_fields=subdoc_fields or None,
            workspace_root=self._workspace_root,
            table_row_keywords=parse_table_row_keywords(
                ctx.get(TABLE_ROW_KEYWORDS_COLUMN, "")
            ),
        )

    def _render_document(
        self,
        tpl_path: Path,
        tpl_out: TemplateMaterialization,
        ctx: dict[str, Any],
        template_format: TemplateFormat,
        *,
        columns: list[str],
        undeclared: frozenset[str],
        data_parent_id: str,
        template_column: str,
        output_filename_column: str | None,
        row_index: int,
        ephemeral: list[Path],
        vfs: VirtualFsService,
    ) -> bytes:
        """渲染到工作空间缓存目录并读回字节；落盘 VFS 由调用方负责。"""
        local_out = self._cache_dir / f"fx-out-{uuid.uuid4().hex}{tpl_path.suffix}"
        ephemeral.append(local_out)
        row_no = row_index + 1
        renderer = self._registry.resolve(tpl_path)
        try:
            if template_format is TemplateFormat.WORD:
                images, subdoc_names = self._prepare_word_context(
                    ctx,
                    vfs=vfs,
                    data_parent_id=data_parent_id,
                    columns=columns,
                    undeclared=undeclared,
                    template_column=template_column,
                    output_filename_column=output_filename_column,
                    ephemeral=ephemeral,
                )
                self._render_word_document(
                    renderer,
                    tpl_path,
                    ctx,
                    local_out,
                    image_fields=images,
                    subdoc_fields=subdoc_names,
                )
            else:
                renderer.render_document(tpl_path, ctx, local_out)
        except ValueError:
            # 含子文档损坏等已由模板引擎给出的明确信息，不再包一层。
            raise
        except (PackageNotFoundError, BadZipFile) as exc:
            log_parts = [f"第 {row_no} 行", f"主模板磁盘路径={tpl_path}"]
            if tpl_out.vfs_node_id:
                log_parts.append(f"主模板 VFS node_id={tpl_out.vfs_node_id}")
            if tpl_out.resolved_display_name:
                log_parts.append(f"主模板文件名「{tpl_out.resolved_display_name}」")
            log_msg = (
                f"主模板无法作为有效的 {template_format.display_name} 文件"
                f"（{template_format.suffix} 须为完整 OPC/ZIP）打开，可能文件损坏或被截断。"
                f"{';'.join(log_parts)}。底层错误: {type(exc).__name__}: {exc}"
            )
            logger.warning("batch_docx 主模板解析失败: {}", log_msg)
            tpl_part = (
                f"「{tpl_out.resolved_display_name}」" if tpl_out.resolved_display_name else ""
            )
            raise ValueError(
                f"第 {row_no} 行：主模板{tpl_part}无法打开（文件可能损坏或被截断）。",
            ) from exc
        except Exception as exc:  # noqa: BLE001
            log_parts = [f"第 {row_no} 行", f"主模板路径={tpl_path}"]
            if tpl_out.vfs_node_id:
                log_parts.append(f"主模板 VFS node_id={tpl_out.vfs_node_id}")
            log_msg = (
                f"渲染 {template_format.display_name} 时出错"
                f"（{';'.join(log_parts)}）: {type(exc).__name__}: {exc}"
            )
            logger.exception("batch_docx 非预期渲染错误: {}", log_msg)
            hint = "请检查模板与子文档。" if template_format is TemplateFormat.WORD else "请检查模板与数据。"
            raise RuntimeError(
                f"第 {row_no} 行：生成 {template_format.display_name} 时出错，{hint}",
            ) from exc
        return local_out.read_bytes()


def _unlink(path: Path) -> None:
    try:
        path.unlink(missing_ok=True)
    except OSError:
        pass


__all__ = ["BatchDocxRowRenderer", "RenderedRow"]
