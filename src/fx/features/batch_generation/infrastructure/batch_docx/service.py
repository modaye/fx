"""从 pandas 数据表批量渲染 Word 模板并写入虚拟目录（对齐 py-tplx 生成语义）。

逐行渲染在 :mod:`fx.features.batch_generation.infrastructure.batch_docx.renderer`，模板/子文档单元格物化在
:mod:`fx.features.batch_generation.infrastructure.batch_docx.paths`，上下文组装在 :mod:`fx.features.batch_generation.infrastructure.batch_docx.context`，
输出命名与落盘在 :mod:`fx.features.batch_generation.infrastructure.batch_docx.output`。本模块只保留批量循环与结果记账。
"""

from __future__ import annotations

import re
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path

import pandas as pd
from loguru import logger

from fx.domain.template_generation import DEFAULT_OUTPUT_NAME_RULE
from fx.features.batch_generation.infrastructure.batch_docx.output import (
    derive_rel_dirs_and_fname,
    output_parent_for_relative_dirs,
    put_generated_file,
)
from fx.features.batch_generation.infrastructure.batch_docx.paths import workspace_cache_dir
from fx.features.batch_generation.infrastructure.batch_docx.renderer import BatchDocxRowRenderer
from fx.services.template_engine import build_default_registry
from fx.services.template_engine.base import RendererRegistry
from fx.core.vfs.service import ROOT_NODE_ID, VirtualFsService

_BOTTOM_LAYER_ERR_RE = re.compile(r"底层错误:\s*.+$", re.DOTALL)


def user_facing_row_error(exc: BaseException) -> str:
    """
    将批量生成逐行异常转为面向用户/弹窗的简短说明。

    完整异常与路径等信息应仅写入日志，不进入 ``BatchDocxBatchResult.errors`` 或任务中心说明列。
    """
    raw = str(exc).strip()
    text = _BOTTOM_LAYER_ERR_RE.sub("", raw).strip()

    if isinstance(exc, ValueError) and "子文档列" in text:
        return text
    # Excel 渲染器已给出精确到单元格的说明，直接透传，不再套用 Word 场景话术。
    if isinstance(exc, ValueError) and "单元格" in text:
        return text

    row_m = re.search(r"第\s*(\d+)\s*行", text)
    row_prefix = f"第 {row_m.group(1)} 行：" if row_m else ""
    tpl_m = re.search(r"(?:主模板|模板)文件名?「([^」]+)」", text)

    if isinstance(exc, FileNotFoundError) or (
        isinstance(exc, ValueError) and "找不到" in text and "模板" in text
    ):
        if tpl_m:
            return f"{row_prefix}找不到或无法读取主模板「{tpl_m.group(1)}」。"
        return f"{row_prefix}找不到或无法读取主模板。".strip() or "找不到或无法读取主模板。"

    if isinstance(exc, ValueError) and "主模板无法" in text:
        tpl_part = f"「{tpl_m.group(1)}」" if tpl_m else ""
        if "占位符变量" in text:
            return f"{row_prefix}主模板{tpl_part}无法解析占位符（文件可能损坏或被截断）。"
        return f"{row_prefix}主模板{tpl_part}无法打开（文件可能损坏或被截断）。"

    if isinstance(exc, RuntimeError) and ("生成 Word" in text or "渲染 Word" in text):
        return f"{row_prefix}生成 Word 时出错，请检查模板与子文档。".strip() or (
            "生成 Word 时出错，请检查模板与子文档。"
        )

    if isinstance(exc, RuntimeError) and "生成 Excel" in text:
        return f"{row_prefix}生成 Excel 时出错，请检查模板与数据。".strip() or (
            "生成 Excel 时出错，请检查模板与数据。"
        )

    if isinstance(exc, ValueError) and text:
        return text

    if row_prefix:
        return f"{row_prefix}生成失败，请检查模板与输出设置。"
    return "生成失败，请检查模板与输出设置。"


@dataclass
class BatchDocxBatchResult:
    """
    单次批量任务的统计结果。

    ``row_details``：每项为 ``(数据表行号 0-based, 状态, 说明)``，与勾选行处理顺序一致。

    ``cancelled``：用户在处理中途请求中断（未处理行不再执行）。
    """

    success: int = 0
    skipped: int = 0
    failed: int = 0
    errors: list[tuple[int, str]] = field(default_factory=list)
    created_node_ids: list[str] = field(default_factory=list)
    row_details: list[tuple[int, str, str]] = field(default_factory=list)
    cancelled: bool = False


class BatchDocxGenerationService:
    """
    将表格中行数据映射为 docxtpl 上下文，解析模板路径（VFS / 工作区磁盘），并写入输出目录。

    依赖列（与 py-tplx 兼容）：

    - ``模板文件`` / ``模版文件``：模板 docx；
    - ``保存文件名``（py-tplx 工具栏要求该列在可见列中；可选列 ``输出文件名`` 仅在同表存在时参与解析）；
    - ``需清空行表格所带字符``（可选）：逗号分隔关键字，用于圈定含该说明的 Word 表格；生成后删除这些表格中**整行均为空白**的单元格行（不误删仍含说明文字的指示行）。若渲染后文档中已无关键字，则对所有表格执行空白行删除；
    - 子文档：除模板/输出/关键字等元数据列外，**仅当列名为当前主模板中 docxtpl 未声明占位符
      集合所出现**且单元格值为可解析 .doc/.docx 路径时，才物化并嵌套子文档；VFS 路径会先
      物化到工作空间 ``.fx-cache/batch-docx`` 再交给模板引擎（避免未在模板中使用的列因损坏
      子文档路径导致整行失败）。
    - 内嵌图片：表头含「图片」的列中，**仅当列名出现在主模板未声明占位符集合中时**才绑定
      ``InlineImage``，与子文档过滤策略一致。
    """

    def __init__(
        self,
        workspace_root: Path,
        registry: RendererRegistry | None = None,
    ) -> None:
        self._workspace_root = workspace_root.resolve()
        self._registry = registry or build_default_registry()
        self._cache_dir = workspace_cache_dir(self._workspace_root)

    def run(
        self,
        vfs: VirtualFsService,
        *,
        data_node_id: str,
        df: pd.DataFrame,
        row_indices: list[int],
        template_column: str,
        output_filename_column: str | None,
        output_parent_id: str,
        conflict_strategy: str = "auto_rename",
        name_rule: str = DEFAULT_OUTPUT_NAME_RULE,
        progress: Callable[[int, int, str], None] | None = None,
        interrupt_check: Callable[[], bool] | None = None,
    ) -> BatchDocxBatchResult:
        """逐行渲染并落盘。整批结束后才删除共享的主模板副本。"""
        result = BatchDocxBatchResult()
        data_node = vfs.get(data_node_id)
        if data_node is None:
            raise ValueError("数据文件节点不存在")
        data_parent_id = data_node.parent_id or ROOT_NODE_ID

        total = len(row_indices)
        columns = list(df.columns)
        renderer = BatchDocxRowRenderer(self._registry, self._workspace_root, self._cache_dir)
        try:
            # 整批生成合成一次提交：几百个文件逐个提交时，fsync 占掉相当一部分时间。
            # 行级失败仍然各自记录，不影响已成功的行；整段异常才整体回滚。
            with vfs.unit_of_work():
                for i, row_index in enumerate(row_indices):
                    if interrupt_check is not None and interrupt_check():
                        result.cancelled = True
                        break
                    ephemeral: list[Path] = []
                    try:
                        if progress is not None:
                            progress(i + 1, total, f"第 {row_index + 1} 行")
                        rendered = renderer.render(
                            vfs,
                            data_node_id=data_node_id,
                            data_parent_id=data_parent_id,
                            row_index=row_index,
                            row=df.iloc[row_index],
                            columns=columns,
                            template_column=template_column,
                            output_filename_column=output_filename_column,
                            ephemeral=ephemeral,
                        )
                        rel_dirs, out_fname = derive_rel_dirs_and_fname(
                            df,
                            row_index,
                            rendered.template_stem,
                            rendered.context,
                            output_filename_column,
                            name_rule,
                            rendered.template_format.suffix,
                        )
                        node_id, skip = put_generated_file(
                            vfs,
                            output_parent_for_relative_dirs(output_parent_id, rel_dirs),
                            rel_dirs,
                            out_fname,
                            rendered.content,
                            conflict_strategy,
                        )
                        if skip == "skip":
                            result.skipped += 1
                            result.row_details.append(
                                (row_index, "跳过", "目标位置已存在同名文件，当前策略为跳过"),
                            )
                        elif node_id:
                            result.success += 1
                            result.created_node_ids.append(node_id)
                            result.row_details.append((row_index, "成功", out_fname))
                    except Exception as e:  # noqa: BLE001
                        result.failed += 1
                        user_err = user_facing_row_error(e)
                        logger.warning(
                            "batch_docx 行失败: row_1based={} data_node_id={} error_type={} "
                            "user={!r} detail={}",
                            row_index + 1,
                            data_node_id,
                            type(e).__name__,
                            user_err,
                            e,
                        )
                        result.errors.append((row_index, user_err))
                        result.row_details.append((row_index, "失败", user_err))
                    finally:
                        for path in ephemeral:
                            try:
                                path.unlink(missing_ok=True)
                            except OSError:
                                pass
        finally:
            renderer.close()
        return result


__all__ = [
    "BatchDocxBatchResult",
    "BatchDocxGenerationService",
    "user_facing_row_error",
]
