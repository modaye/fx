"""校验数据行引用的模板中占位符是否能与表头列对上（Word / Excel 均适用）。"""

from __future__ import annotations

from collections.abc import Callable
from pathlib import Path
from zipfile import BadZipFile

import pandas as pd
from docx.opc.exceptions import PackageNotFoundError
from loguru import logger

from fx.core.document.templates import build_default_registry
from fx.core.document.templates.base import DocumentRenderer, RendererRegistry
from fx.core.vfs.service import ROOT_NODE_ID, VirtualFsService
from fx.features.batch_generation.application.dtos import TemplateMarkerValidationResult
from fx.features.batch_generation.infrastructure.batch_docx.context import row_context
from fx.features.batch_generation.infrastructure.batch_docx.paths import materialize_template_path_outcome


class TemplateMarkerValidationService:
    """
    按勾选行物化主模板，提取模板占位符，并与数据表列名比对。

    判定规则：模板中出现的每个占位符名，须在当前行对应的数据列（表头）中存在；
    否则记为「标签不匹配」。模板无法打开/解析时记为失败。

    占位符提取按模板后缀交给对应的 :class:`DocumentRenderer`，因此同一套校验逻辑
    对 Word 与 Excel 模板都适用。
    """

    def __init__(
        self,
        workspace_root: Path,
        registry: RendererRegistry | None = None,
    ) -> None:
        self._workspace_root = workspace_root.resolve()
        self._registry = registry or build_default_registry()

    def _resolve_renderer(self, tpl_path: Path, display: str) -> DocumentRenderer:
        """按模板后缀取渲染器；不支持的后缀转成面向用户的 :class:`ValueError`。"""
        try:
            return self._registry.resolve(tpl_path)
        except ValueError as exc:
            suffix = Path(display or tpl_path.name).suffix
            raise ValueError(
                f"模板「{display or tpl_path.name}」格式不受支持（{suffix}）：{exc}",
            ) from exc

    def run(
        self,
        vfs: VirtualFsService,
        *,
        data_node_id: str,
        df: pd.DataFrame,
        row_indices: list[int],
        template_column: str,
        data_source_name: str = "",
        progress: Callable[[int, int, str], None] | None = None,
        interrupt_check: Callable[[], bool] | None = None,
    ) -> TemplateMarkerValidationResult:
        """对指定行执行模板标记校验。"""
        result = TemplateMarkerValidationResult(
            data_source_name=data_source_name,
            total=len(row_indices),
            processed=0,
            ok_count=0,
            bad_count=0,
        )
        data_node = vfs.get(data_node_id)
        if data_node is None:
            raise ValueError("数据文件节点不存在")
        data_parent_id = data_node.parent_id or ROOT_NODE_ID
        columns = {str(c).strip() for c in df.columns}

        total = len(row_indices)
        tpl_var_cache: dict[str, frozenset[str]] = {}

        for i, row_index in enumerate(row_indices):
            if interrupt_check is not None and interrupt_check():
                result.cancelled = True
                break
            ephemeral: list[Path] = []
            try:
                if progress is not None:
                    progress(i + 1, total, f"校验第 {row_index + 1} 行")
                row = df.iloc[row_index]
                ctx = row_context(row)
                tpl_raw = ctx.get(template_column)
                tpl_out = materialize_template_path_outcome(
                    vfs,
                    data_parent_id,
                    self._workspace_root,
                    str(tpl_raw or ""),
                    ephemeral,
                )
                tpl_path = tpl_out.path
                display = tpl_out.resolved_display_name or (
                    tpl_path.name if tpl_path is not None else ""
                )

                if tpl_path is None or not tpl_path.is_file():
                    msg = (
                        f"找不到或无法读取主模板「{display}」"
                        if display
                        else "找不到或无法读取主模板"
                    )
                    result.bad_count += 1
                    result.errors.append((row_index, msg))
                    result.row_details.append((row_index, "模板缺失", msg))
                    continue

                cache_key = str(tpl_path.resolve())
                if cache_key not in tpl_var_cache:
                    try:
                        renderer = self._resolve_renderer(tpl_path, display)
                        tpl_var_cache[cache_key] = frozenset(
                            renderer.extract_variables(tpl_path)
                        )
                    except (PackageNotFoundError, BadZipFile, OSError, ValueError) as exc:
                        msg = (
                            f"主模板「{display}」无法解析占位符"
                            f"（{type(exc).__name__}）"
                        )
                        logger.warning("模板标记校验解析失败: {} — {}", msg, exc)
                        result.bad_count += 1
                        result.errors.append((row_index, msg))
                        result.row_details.append((row_index, "模板无法解析", msg))
                        continue

                variables = tpl_var_cache[cache_key]
                # 与表头比对（列名 strip 后）；模板变量按原名与 strip 后列名匹配
                missing = sorted(
                    v for v in variables if v not in columns and v.strip() not in columns
                )
                if missing:
                    listed = "\n".join(f"  · {name}" for name in missing)
                    msg = f"模板「{display}」占位符无法对上数据列：\n{listed}"
                    result.bad_count += 1
                    result.errors.append((row_index, msg))
                    result.row_details.append((row_index, "标签不匹配", msg))
                else:
                    n = len(variables)
                    detail = (
                        f"模板「{display}」· {n} 个占位符均能对上表头"
                        if n
                        else f"模板「{display}」· 无占位符"
                    )
                    result.ok_count += 1
                    result.row_details.append((row_index, "通过", detail))
            finally:
                for p in ephemeral:
                    try:
                        p.unlink(missing_ok=True)
                    except OSError:
                        pass
                result.processed = i + 1

        return result


__all__ = [
    "TemplateMarkerValidationService",
]
