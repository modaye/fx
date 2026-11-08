"""模板单元格 → 本机可读的模板文件路径。

工作区（VFS）里的模板优先于工作空间磁盘上的同名旧文件；VFS 来源的模板会物化到
``<workspace_root>/.fx-cache/batch-docx``，由调用方登记并在用完后删除。

可接受的模板后缀由 :data:`TEMPLATE_SUFFIXES_TUPLE` 统一给出（Word 与 Excel 模板同权），
新增格式时只需在 :class:`~fx.services.template_engine.base.TemplateFormat` 中登记。
"""

from __future__ import annotations

import uuid
from dataclasses import dataclass
from pathlib import Path

from fx.services.template_engine.base import TemplateFormat
from fx.services.virtual_fs import ROOT_NODE_ID, VirtualFsService

# 相对工作空间根目录；用于 VFS 模板/子文档物化与渲染中间文件，避免使用系统 %TEMP%。
_CACHE_REL = Path(".fx-cache") / "batch-docx"

# 模板与子文档接受的后缀。``.doc`` 仅可能出现在子文档路径判定里。
_WORD_SUFFIXES_TUPLE = (".docx", ".doc")

# 可作为**主模板**的后缀：由统一格式枚举推导，Word 与 Excel 并列。
TEMPLATE_SUFFIXES_TUPLE: tuple[str, ...] = TemplateFormat.all_suffixes()
TEMPLATE_SUFFIXES = frozenset(TEMPLATE_SUFFIXES_TUPLE)


def workspace_cache_dir(workspace_root: Path) -> Path:
    """
    返回当前工作空间下批量生成专用缓存目录，并确保已创建。

    路径形如 ``<workspace_root>/.fx-cache/batch-docx``；行级渲染结束后仍会删除
    本行产生的临时文件，目录内通常仅短暂存在文件。
    """
    d = (workspace_root.resolve() / _CACHE_REL).resolve()
    d.mkdir(parents=True, exist_ok=True)
    return d


def _split_path_parts(raw: str) -> list[str]:
    text = str(raw).strip().replace("\\", "/")
    return [p for p in text.split("/") if p and p != "."]


def _walk_resolve_template_node_id_with_reason(
    vfs: VirtualFsService,
    start_parent_id: str,
    parts: list[str],
) -> tuple[str | None, str | None]:
    """
    在 VFS 上按相对路径解析模板文件节点（.docx / .xlsx）。

    成功时返回 ``(node_id, None)``；任一步失败时返回 ``(None, 中文原因)``（便于与模板单元格对照排查）。
    """
    if not parts:
        return None, "路径片段为空"
    cur = start_parent_id
    for idx, seg in enumerate(parts[:-1]):
        found = vfs.find_child_folder_by_name(cur, seg)
        if found is None:
            return None, f"在父节点 id={cur} 下找不到子文件夹「{seg}」（路径第 {idx + 1} 段）"
        cur = found.id
    fname = parts[-1]
    f = vfs.find_child_file_by_name(cur, fname)
    if f is None:
        return None, f"在父节点 id={cur} 下找不到名为「{fname}」的文件"
    if not f.name.lower().endswith(TEMPLATE_SUFFIXES_TUPLE):
        supported = "/".join(TEMPLATE_SUFFIXES_TUPLE)
        return None, f"找到「{f.name}」但后缀不是 {supported}（node_id={f.id}）"
    return f.id, None


@dataclass(frozen=True)
class TemplateMaterialization:
    """模板物化结果：成功时 ``path`` 非空且 ``failure_reason`` 为空字符串。"""

    path: Path | None
    failure_reason: str
    vfs_node_id: str | None = None
    resolved_display_name: str | None = None


def materialize_template_path_outcome(
    vfs: VirtualFsService,
    data_parent_id: str,
    workspace_root: Path,
    raw_cell: str,
    ephemeral: list[Path],
) -> TemplateMaterialization:
    """
    将单元格中的模板说明解析为本机可读的模板 Path（VFS 来源时写入工作空间缓存目录）。

    接受的后缀由 :data:`TEMPLATE_SUFFIXES` 给出（Word / Excel 并列）。
    与仅返回 ``Path | None`` 的旧逻辑不同：在「树里看得见文件但读失败」等场景给出明确 ``failure_reason``，
    避免误报成「未找到模板」。
    """
    text = str(raw_cell).strip()
    if not text:
        return TemplateMaterialization(None, "模板列单元格为空")

    p = Path(text)
    if p.is_absolute():
        if p.is_file() and p.suffix.lower() in TEMPLATE_SUFFIXES:
            rp = p.resolve()
            return TemplateMaterialization(rp, "", None, rp.name)
        if p.is_file():
            supported = "/".join(TEMPLATE_SUFFIXES_TUPLE)
            return TemplateMaterialization(
                None,
                f"绝对路径指向的文件存在，但后缀不是可用的模板格式"
                f"（需为 {supported}，当前为 {p.suffix!r}）: {p}",
            )
        if p.exists():
            return TemplateMaterialization(None, f"绝对路径存在但不是常规文件（可能为目录）: {p}")
        return TemplateMaterialization(None, f"绝对路径磁盘上不存在该文件: {p}")

    parts = _split_path_parts(text)
    if not parts:
        return TemplateMaterialization(None, f"无法将模板路径解析为有效片段: {text!r}")

    walk_notes: list[str] = []
    for scope_label, start_id in (
        ("数据表所在父目录", data_parent_id),
        ("工作空间根目录", ROOT_NODE_ID),
    ):
        nid, wreason = _walk_resolve_template_node_id_with_reason(vfs, start_id, parts)
        if nid is None:
            walk_notes.append(f"自{scope_label}解析: {wreason}")
            continue
        node = vfs.get(nid)
        vfs_name = node.name if node is not None else parts[-1]
        try:
            data = vfs.read_file_bytes(nid)
        except Exception as exc:  # noqa: BLE001
            return TemplateMaterialization(
                None,
                f"已在工作区定位到模板「{vfs_name}」（node_id={nid}），但读取内容失败: "
                f"{type(exc).__name__}: {exc}",
                nid,
                vfs_name,
            )
        ext = Path(parts[-1]).suffix or ".docx"
        cache = workspace_cache_dir(workspace_root)
        tmp = cache / f"fx-tpl-{uuid.uuid4().hex}{ext}"
        tmp.write_bytes(data)
        ephemeral.append(tmp)
        return TemplateMaterialization(tmp.resolve(), "", nid, vfs_name)

    # 工作区树里没有同名模板时，才使用工作空间目录上的同名文件。
    # 树内文件是用户在平台里保存后的内容；目录里的同名旧文件不能盖过它。
    norm = text.replace("\\", "/")
    disk_candidates = (workspace_root / norm, workspace_root / parts[-1])
    seen: set[Path] = set()
    for candidate in disk_candidates:
        try:
            resolved = candidate.resolve()
        except OSError:
            continue
        if resolved in seen:
            continue
        seen.add(resolved)
        if candidate.is_file() and candidate.suffix.lower() in TEMPLATE_SUFFIXES:
            return TemplateMaterialization(resolved, "", None, resolved.name)

    joined = "；".join(walk_notes)
    return TemplateMaterialization(
        None,
        f"未在工作区目录树中解析到可用的模板文件。{joined}。原始单元格: {text!r}",
    )


def materialize_template_path(
    vfs: VirtualFsService,
    data_parent_id: str,
    workspace_root: Path,
    raw_cell: str,
    ephemeral: list[Path],
) -> Path | None:
    """将单元格中的模板说明解析为本机可读的模板 Path；失败时返回 ``None``。"""
    return materialize_template_path_outcome(
        vfs, data_parent_id, workspace_root, raw_cell, ephemeral
    ).path


def resolve_folder_chain_readonly(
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


__all__ = [
    "TEMPLATE_SUFFIXES",
    "TEMPLATE_SUFFIXES_TUPLE",
    "TemplateMaterialization",
    "materialize_template_path",
    "materialize_template_path_outcome",
    "resolve_folder_chain_readonly",
    "workspace_cache_dir",
]
