"""从 pandas 数据表批量渲染 Word 模板并写入虚拟目录（对齐 py-tplx 生成语义）。"""

from __future__ import annotations

import math
import re
import uuid
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable

import pandas as pd
from docx.opc.exceptions import PackageNotFoundError
from loguru import logger
from zipfile import BadZipFile

from fx.domain.template_generation import (
    DEFAULT_OUTPUT_NAME_RULE,
    ILLEGAL_FILENAME_CHARS,
    OUTPUT_FILENAME_COLUMNS,
    TABLE_ROW_KEYWORDS_COLUMN,
    TEMPLATE_FILE_COLUMNS,
    image_column_candidates,
    parse_output_relative_path,
)
from fx.services.template_engine_service import TemplateEngineService
from fx.services.virtual_fs import ROOT_NODE_ID, VirtualFsError, VirtualFsService

# 相对工作空间根目录；用于 VFS 模板/子文档物化与渲染中间文件，避免使用系统 %TEMP%。
_BATCH_DOCX_CACHE_REL = Path(".fx-cache") / "batch-docx"


def workspace_batch_docx_cache_dir(workspace_root: Path) -> Path:
    """
    返回当前工作空间下批量 Word 专用缓存目录，并确保已创建。

    路径形如 ``<workspace_root>/.fx-cache/batch-docx``；行级渲染结束后仍会删除
    本行产生的临时文件，目录内通常仅短暂存在文件。
    """
    d = (workspace_root.resolve() / _BATCH_DOCX_CACHE_REL).resolve()
    d.mkdir(parents=True, exist_ok=True)
    return d


_BOTTOM_LAYER_ERR_RE = re.compile(r"底层错误:\s*.+$", re.DOTALL)


def user_facing_batch_docx_row_error(exc: BaseException) -> str:
    """
    将批量生成逐行异常转为面向用户/弹窗的简短说明。

    完整异常与路径等信息应仅写入日志，不进入 ``BatchDocxBatchResult.errors`` 或任务中心说明列。
    """
    raw = str(exc).strip()
    text = _BOTTOM_LAYER_ERR_RE.sub("", raw).strip()

    if isinstance(exc, ValueError) and "子文档列" in text:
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

    if isinstance(exc, RuntimeError) and "渲染 Word" in text:
        return f"{row_prefix}生成 Word 时出错，请检查模板与子文档。".strip() or (
            "生成 Word 时出错，请检查模板与子文档。"
        )

    if isinstance(exc, ValueError) and text:
        return text

    if row_prefix:
        return f"{row_prefix}生成失败，请检查模板、子文档与输出设置。"
    return "生成失败，请检查模板、子文档与输出设置。"


def _split_path_parts(raw: str) -> list[str]:
    text = str(raw).strip().replace("\\", "/")
    return [p for p in text.split("/") if p and p not in (".",)]


def _walk_resolve_docx_node_id_with_reason(
    vfs: VirtualFsService,
    start_parent_id: str,
    parts: list[str],
) -> tuple[str | None, str | None]:
    """
    在 VFS 上按相对路径解析 .doc/.docx 文件节点。

    成功时返回 ``(node_id, None)``；任一步失败时返回 ``(None, 中文原因)``（便于与模板单元格对照排查）。
    """
    if not parts:
        return None, "路径片段为空"
    cur = start_parent_id
    for idx, seg in enumerate(parts[:-1]):
        nxt = None
        for ch in vfs.list_children(cur):
            if ch.is_folder and vfs._same_fs_name(ch.name, seg):
                nxt = ch.id
                break
        if nxt is None:
            return None, f"在父节点 id={cur} 下找不到子文件夹「{seg}」（路径第 {idx + 1} 段）"
        cur = nxt
    fname = parts[-1]
    f = vfs.find_child_file_by_name(cur, fname)
    if f is None:
        return None, f"在父节点 id={cur} 下找不到名为「{fname}」的文件"
    low = f.name.lower()
    if not low.endswith((".docx", ".doc")):
        return None, f"找到「{f.name}」但后缀不是 .doc/.docx（node_id={f.id}）"
    return f.id, None


@dataclass(frozen=True)
class _MaterializedTemplateOutcome:
    """模板物化结果：成功时 ``path`` 非空且 ``failure_reason`` 为空字符串。"""

    path: Path | None
    failure_reason: str
    vfs_template_node_id: str | None = None
    resolved_display_name: str | None = None


def _materialize_template_path_outcome(
    vfs: VirtualFsService,
    data_parent_id: str,
    workspace_root: Path,
    raw_cell: str,
    ephemeral: list[Path],
) -> _MaterializedTemplateOutcome:
    """
    将单元格中的模板说明解析为本机可读 .docx Path（VFS 来源时写入工作空间缓存目录）。

    与仅返回 ``Path | None`` 的旧逻辑不同：在「树里看得见文件但读失败」等场景给出明确 ``failure_reason``，
    避免误报成「未找到模板」。
    """
    text = str(raw_cell).strip()
    if not text:
        return _MaterializedTemplateOutcome(None, "模板列单元格为空")

    p = Path(text)
    if p.is_absolute():
        if p.is_file() and p.suffix.lower() in {".docx", ".doc"}:
            rp = p.resolve()
            return _MaterializedTemplateOutcome(rp, "", None, rp.name)
        if p.is_file():
            return _MaterializedTemplateOutcome(
                None,
                f"绝对路径指向的文件存在，但后缀不是 Word 模板（当前为 {p.suffix!r}）: {p}",
            )
        if p.exists():
            return _MaterializedTemplateOutcome(None, f"绝对路径存在但不是常规文件（可能为目录）: {p}")
        return _MaterializedTemplateOutcome(None, f"绝对路径磁盘上不存在该文件: {p}")

    norm = text.replace("\\", "/")
    rel_ws = workspace_root / norm
    if rel_ws.is_file() and rel_ws.suffix.lower() in {".docx", ".doc"}:
        rp = rel_ws.resolve()
        return _MaterializedTemplateOutcome(rp, "", None, rp.name)

    parts = _split_path_parts(text)
    if not parts:
        return _MaterializedTemplateOutcome(None, f"无法将模板路径解析为有效片段: {text!r}")

    stem_candidate = workspace_root / parts[-1]
    if stem_candidate.is_file() and stem_candidate.suffix.lower() in {".docx", ".doc"}:
        rp = stem_candidate.resolve()
        return _MaterializedTemplateOutcome(rp, "", None, rp.name)

    walk_notes: list[str] = []
    for scope_label, start_id in (
        ("数据表所在父目录", data_parent_id),
        ("工作空间根目录", ROOT_NODE_ID),
    ):
        nid, wreason = _walk_resolve_docx_node_id_with_reason(vfs, start_id, parts)
        if nid is None:
            walk_notes.append(f"自{scope_label}解析: {wreason}")
            continue
        node = vfs.get(nid)
        vfs_name = node.name if node is not None else parts[-1]
        try:
            data = vfs.read_file_bytes(nid)
        except (VirtualFsError, OSError) as exc:
            return _MaterializedTemplateOutcome(
                None,
                f"已在工作区定位到模板「{vfs_name}」（node_id={nid}），但读取内容失败: "
                f"{type(exc).__name__}: {exc}",
                nid,
                vfs_name,
            )
        except Exception as exc:  # noqa: BLE001
            return _MaterializedTemplateOutcome(
                None,
                f"已在工作区定位到模板「{vfs_name}」（node_id={nid}），但读取内容失败: "
                f"{type(exc).__name__}: {exc}",
                nid,
                vfs_name,
            )
        ext = Path(parts[-1]).suffix or ".docx"
        cache = workspace_batch_docx_cache_dir(workspace_root)
        tmp = cache / f"fx-tpl-{uuid.uuid4().hex}{ext}"
        tmp.write_bytes(data)
        ephemeral.append(tmp)
        return _MaterializedTemplateOutcome(tmp.resolve(), "", nid, vfs_name)

    joined = "；".join(walk_notes)
    return _MaterializedTemplateOutcome(
        None,
        f"未在工作区目录树中解析到可用的 Word 模板文件。{joined}。原始单元格: {text!r}",
    )


def _materialize_template_path(
    vfs: VirtualFsService,
    data_parent_id: str,
    workspace_root: Path,
    raw_cell: str,
    ephemeral: list[Path],
) -> Path | None:
    """将单元格中的模板说明解析为本机可读 .docx Path；失败时返回 ``None``（兼容旧调用方）。"""
    o = _materialize_template_path_outcome(vfs, data_parent_id, workspace_root, raw_cell, ephemeral)
    return o.path


def _row_context(series: pd.Series) -> dict[str, Any]:
    out: dict[str, Any] = {}
    for k, v in series.items():
        key = str(k)
        if isinstance(v, float) and math.isnan(v):
            out[key] = ""
        else:
            out[key] = v
    return out


def _parse_table_row_keywords(raw: Any) -> list[str]:
    if raw is None:
        return []
    if isinstance(raw, float) and math.isnan(raw):
        return []
    text = str(raw).strip()
    if not text:
        return []
    return [kw.strip() for kw in text.split(",") if kw.strip()]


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


def _reserved_subdoc_skip_keys(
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


def _collect_subdoc_paths(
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

    :class:`~fx.services.template_engine_service.TemplateEngineService` 的
    ``_apply_subdocuments`` 仅用 ``workspace_root`` 解析字符串，无法识别纯 VFS 路径；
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
        suf = Path(v.strip()).suffix.lower()
        if suf not in {".docx", ".doc"}:
            continue
        mp_out = _materialize_template_path_outcome(vfs, data_parent_id, workspace_root, v, ephemeral)
        mp = mp_out.path
        if mp is not None and mp.is_file():
            out[key] = mp
        elif mp_out.failure_reason:
            logger.warning(
                "batch_docx 子文档列未能物化: column={!r} cell={!r} vfs_node_id={} detail={}",
                key,
                (v.strip()[:500] + ("…" if len(v.strip()) > 500 else "")),
                mp_out.vfs_template_node_id or "-",
                mp_out.failure_reason,
            )
    return out


def _build_output_name(
    rule: str,
    row_data: dict[str, Any],
    row_index: int,
    template_stem: str,
) -> str:
    """默认文件名规则（含 {{行号}}、{{模板名}}、{{列名}}）。"""
    name = rule.replace("{{行号}}", str(row_index + 1).zfill(3))
    name = name.replace("{{模板名}}", template_stem)
    for key, val in row_data.items():
        name = name.replace(f"{{{{{key}}}}}", str(val))
    if not name.lower().endswith(".docx"):
        name += ".docx"
    return re.sub(ILLEGAL_FILENAME_CHARS, "_", name)


def _image_fields_for_row(
    context: dict[str, Any],
    columns: list[str],
    workspace_root: Path,
) -> dict[str, Path]:
    out: dict[str, Path] = {}
    for col in image_column_candidates(columns):
        val = context.get(col)
        if not val:
            continue
        p = _resolve_disk_media(workspace_root, str(val))
        if p is not None and p.is_file():
            suf = p.suffix.lower()
            if suf in {".png", ".jpg", ".jpeg", ".gif", ".bmp", ".webp"}:
                out[str(col)] = p
    return out


def _resolve_folder_chain_readonly(
    vfs: VirtualFsService,
    start_parent_id: str,
    segments: list[str],
) -> str | None:
    """
    在不创建目录的前提下，解析 ``start_parent_id/segments`` 末级文件夹 id。

    任一段缺失时返回 ``None``（运行期 ``ensure_folder_chain`` 会补建，此时目标路径上尚不可能存在末级文件）。
    """
    cur = start_parent_id
    for seg in segments:
        f = vfs.find_child_folder_by_name(cur, seg)
        if f is None:
            return None
        cur = f.id
    return cur


def _derive_rel_dirs_and_out_fname(
    df: pd.DataFrame,
    row_index: int,
    tpl_path: Path,
    ctx: dict[str, Any],
    output_filename_column: str | None,
    name_rule: str,
) -> tuple[list[str], str]:
    """
    由行上下文与模板路径推导落盘的相对目录与文件名（与 ``run`` 中逻辑一致）。

    ``保存文件名`` 列存在但单元格非法时抛出 ``ValueError``（与 ``parse_output_relative_path`` 一致）。
    """
    if output_filename_column and str(output_filename_column) in df.columns:
        raw_name = ctx.get(output_filename_column, "")
        raw_str = "" if raw_name is None else str(raw_name).strip()
        if raw_str:
            rel_dirs, out_fname = parse_output_relative_path(raw_str)
        else:
            rel_dirs, out_fname = [], _build_output_name(
                name_rule,
                ctx,
                row_index,
                tpl_path.stem,
            )
    else:
        rel_dirs, out_fname = [], _build_output_name(
            name_rule,
            ctx,
            row_index,
            tpl_path.stem,
        )
    fname = out_fname.strip()
    if not fname.lower().endswith(".docx"):
        fname = f"{fname}.docx"
    return rel_dirs, fname


def _output_parent_for_relative_dirs(output_parent_id: str, rel_dirs: list[str]) -> str:
    """
    保存文件名含目录段时，按虚拟根目录解析；仅文件名仍落在默认输出父目录。

    用户在数据表中配置的 ``data/template/a.docx`` 通常是从树顶层写起，而不是从数据文件所在
    ``data`` 目录再追加一层 ``data``。
    """
    return ROOT_NODE_ID if rel_dirs else output_parent_id


def planned_batch_docx_output_collides_existing_file(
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
    预检：按与批量生成相同的规则解析每行目标路径，若**任意一行**在最终文件夹下已存在同名 ``.docx`` 文件则返回 True。

    仅做只读遍历，不创建缺失的中间文件夹；模板无法物化或输出路径非法的行跳过（由运行期任务报错）。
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
            ctx = _row_context(row)
            tpl_raw = ctx.get(template_column)
            tpl_path = _materialize_template_path(
                vfs,
                data_parent_id,
                wr,
                str(tpl_raw or ""),
                ephemeral,
            )
            if tpl_path is None or not tpl_path.is_file():
                continue
            try:
                rel_dirs, fname = _derive_rel_dirs_and_out_fname(
                    df,
                    row_index,
                    tpl_path,
                    ctx,
                    output_filename_column,
                    name_rule,
                )
            except ValueError:
                continue

            base_parent_id = _output_parent_for_relative_dirs(output_parent_id, rel_dirs)
            if rel_dirs:
                folder_id = _resolve_folder_chain_readonly(vfs, base_parent_id, rel_dirs)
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


def _put_docx(
    vfs: VirtualFsService,
    parent_id: str,
    relative_dirs: list[str],
    filename: str,
    data: bytes,
    conflict: str,
) -> tuple[str | None, str | None]:
    """
    在 ``parent_id/relative_dirs`` 下落盘 docx。

    返回 ``(node_id, None)`` 成功；``(None, 'skip')`` 跳过；失败抛 ``VirtualFsError`` 或返回错误由上层捕获。
    """
    folder_id = vfs.ensure_folder_chain(parent_id, relative_dirs)
    fname = filename.strip()
    if not fname.lower().endswith(".docx"):
        fname = f"{fname}.docx"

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

    def __init__(self, workspace_root: Path) -> None:
        self._workspace_root = workspace_root.resolve()
        self._tpl = TemplateEngineService()
        self._batch_docx_cache_dir = workspace_batch_docx_cache_dir(self._workspace_root)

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
        result = BatchDocxBatchResult()
        data_node = vfs.get(data_node_id)
        if data_node is None:
            msg = "数据文件节点不存在"
            raise ValueError(msg)
        data_parent_id = data_node.parent_id or ROOT_NODE_ID

        total = len(row_indices)
        tpl_var_cache: dict[str, frozenset[str]] = {}
        for i, row_index in enumerate(row_indices):
            if interrupt_check is not None and interrupt_check():
                result.cancelled = True
                break
            ephemeral: list[Path] = []
            try:
                if progress is not None:
                    progress(i + 1, total, f"第 {row_index + 1} 行")
                row = df.iloc[row_index]
                ctx = _row_context(row)
                tpl_raw = ctx.get(template_column)
                tpl_out = _materialize_template_path_outcome(
                    vfs,
                    data_parent_id,
                    self._workspace_root,
                    str(tpl_raw or ""),
                    ephemeral,
                )
                tpl_path = tpl_out.path
                if tpl_path is None or not tpl_path.is_file():
                    row_no = row_index + 1
                    log_parts = [
                        f"第 {row_no} 行",
                        f"数据表节点 data_node_id={data_node_id}",
                    ]
                    if tpl_out.vfs_template_node_id:
                        log_parts.append(f"模板 node_id={tpl_out.vfs_template_node_id}")
                    if tpl_out.resolved_display_name:
                        log_parts.append(f"模板文件名「{tpl_out.resolved_display_name}」")
                    log_parts.append(f"单元格原文={tpl_raw!r}")
                    log_parts.append(
                        tpl_out.failure_reason or "模板不可用（物化路径为空或临时文件已丢失）",
                    )
                    log_msg = "；".join(log_parts)
                    logger.warning("batch_docx 模板物化失败: {}", log_msg)
                    if tpl_out.resolved_display_name:
                        user_msg = (
                            f"第 {row_no} 行：找不到或无法读取主模板「{tpl_out.resolved_display_name}」。"
                        )
                    else:
                        user_msg = f"第 {row_no} 行：找不到或无法读取主模板。"
                    raise ValueError(user_msg) from None

                logger.debug(
                    "batch_docx 行开始渲染: row_1based={} data_node_id={} vfs_tpl_node_id={} "
                    "tpl_display_name={!r} local_path={}",
                    row_index + 1,
                    data_node_id,
                    tpl_out.vfs_template_node_id or "-",
                    tpl_out.resolved_display_name or tpl_path.name,
                    tpl_path,
                )

                tpl_cache_key = str(tpl_path.resolve())
                if tpl_cache_key not in tpl_var_cache:
                    try:
                        tpl_var_cache[tpl_cache_key] = frozenset(self._tpl.extract_variables(tpl_path))
                    except (PackageNotFoundError, BadZipFile, OSError) as exc:
                        row_no = row_index + 1
                        log_parts = [
                            f"第 {row_no} 行",
                            f"主模板磁盘路径={tpl_path}",
                        ]
                        if tpl_out.vfs_template_node_id:
                            log_parts.append(f"主模板 VFS node_id={tpl_out.vfs_template_node_id}")
                        if tpl_out.resolved_display_name:
                            log_parts.append(f"主模板文件名「{tpl_out.resolved_display_name}」")
                        log_msg = (
                            "主模板无法解析其中的占位符变量（.docx 须为完整 OPC/ZIP），可能文件损坏或被截断。"
                            f"{';'.join(log_parts)}。底层错误: {type(exc).__name__}: {exc}"
                        )
                        logger.warning("batch_docx 主模板变量解析失败: {}", log_msg)
                        tpl_part = (
                            f"「{tpl_out.resolved_display_name}」"
                            if tpl_out.resolved_display_name
                            else ""
                        )
                        raise ValueError(
                            f"第 {row_no} 行：主模板{tpl_part}无法解析占位符（文件可能损坏或被截断）。",
                        ) from exc
                tpl_undeclared = tpl_var_cache[tpl_cache_key]

                sub_paths = _collect_subdoc_paths(
                    ctx,
                    vfs,
                    data_parent_id,
                    self._workspace_root,
                    ephemeral,
                    _reserved_subdoc_skip_keys(template_column, output_filename_column),
                    subdoc_column_allowlist=tpl_undeclared,
                )
                for field_name, local_p in sub_paths.items():
                    ctx[field_name] = str(local_p.resolve())
                subdoc_names = set(sub_paths.keys())

                imgs = _image_fields_for_row(ctx, list(df.columns), self._workspace_root)
                imgs = {k: v for k, v in imgs.items() if k in tpl_undeclared}
                keywords = _parse_table_row_keywords(ctx.get(TABLE_ROW_KEYWORDS_COLUMN, ""))

                local_out = self._batch_docx_cache_dir / f"fx-out-{uuid.uuid4().hex}.docx"
                ephemeral.append(local_out)
                try:
                    self._tpl.render_document(
                        tpl_path,
                        ctx,
                        local_out,
                        imgs or None,
                        subdoc_fields=subdoc_names or None,
                        workspace_root=self._workspace_root,
                        table_row_keywords=keywords or None,
                    )
                except ValueError:
                    # 含子文档损坏等已由模板引擎给出的明确信息，不再包一层。
                    raise
                except (PackageNotFoundError, BadZipFile) as exc:
                    row_no = row_index + 1
                    log_parts = [
                        f"第 {row_no} 行",
                        f"主模板磁盘路径={tpl_path}",
                    ]
                    if tpl_out.vfs_template_node_id:
                        log_parts.append(f"主模板 VFS node_id={tpl_out.vfs_template_node_id}")
                    if tpl_out.resolved_display_name:
                        log_parts.append(f"主模板文件名「{tpl_out.resolved_display_name}」")
                    log_msg = (
                        "主模板无法作为有效 Word（.docx 须为完整 OPC/ZIP）打开，可能文件损坏或被截断。"
                        f"{';'.join(log_parts)}。底层错误: {type(exc).__name__}: {exc}"
                    )
                    logger.warning("batch_docx 主模板解析失败: {}", log_msg)
                    tpl_part = (
                        f"「{tpl_out.resolved_display_name}」"
                        if tpl_out.resolved_display_name
                        else ""
                    )
                    raise ValueError(
                        f"第 {row_no} 行：主模板{tpl_part}无法打开（文件可能损坏或被截断）。",
                    ) from exc
                except Exception as exc:  # noqa: BLE001
                    row_no = row_index + 1
                    log_parts = [
                        f"第 {row_no} 行",
                        f"主模板路径={tpl_path}",
                    ]
                    if tpl_out.vfs_template_node_id:
                        log_parts.append(f"主模板 VFS node_id={tpl_out.vfs_template_node_id}")
                    log_msg = f"渲染 Word 时出错（{';'.join(log_parts)}）: {type(exc).__name__}: {exc}"
                    logger.exception("batch_docx 非预期渲染错误: {}", log_msg)
                    raise RuntimeError(
                        f"第 {row_no} 行：生成 Word 时出错，请检查模板与子文档。",
                    ) from exc
                out_bytes = local_out.read_bytes()

                try:
                    rel_dirs, out_fname = _derive_rel_dirs_and_out_fname(
                        df,
                        row_index,
                        tpl_path,
                        ctx,
                        output_filename_column,
                        name_rule,
                    )
                except ValueError as e:
                    raise ValueError(str(e)) from e

                nid, skip = _put_docx(
                    vfs,
                    _output_parent_for_relative_dirs(output_parent_id, rel_dirs),
                    rel_dirs,
                    out_fname,
                    out_bytes,
                    conflict_strategy,
                )
                if skip == "skip":
                    result.skipped += 1
                    result.row_details.append(
                        (row_index, "跳过", "目标位置已存在同名文件，当前策略为跳过"),
                    )
                elif nid:
                    result.success += 1
                    result.created_node_ids.append(nid)
                    result.row_details.append((row_index, "成功", out_fname))
            except Exception as e:  # noqa: BLE001
                result.failed += 1
                user_err = user_facing_batch_docx_row_error(e)
                logger.warning(
                    "batch_docx 行失败: row_1based={} data_node_id={} error_type={} user={!r} detail={}",
                    row_index + 1,
                    data_node_id,
                    type(e).__name__,
                    user_err,
                    e,
                )
                result.errors.append((row_index, user_err))
                result.row_details.append((row_index, "失败", user_err))
            finally:
                for p in ephemeral:
                    try:
                        p.unlink(missing_ok=True)
                    except OSError:
                        pass
        return result


__all__ = [
    "BatchDocxBatchResult",
    "BatchDocxGenerationService",
    "planned_batch_docx_output_collides_existing_file",
    "user_facing_batch_docx_row_error",
    "workspace_batch_docx_cache_dir",
]
