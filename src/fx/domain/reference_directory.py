"""引用目录：用数据表的一列，在源文件夹里按名称投影出只读子树。

引用目录本身是普通文件夹节点，绑定写在 ``extra`` 里。它的子项不是复制出来的节点，
展开时按表格当前内容重新匹配；匹配到的文件夹可以继续展开真实子树，但整段投影只读。
"""

from __future__ import annotations

import sys
from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from fx.domain.dtos import NodeDTO

DEFAULT_REFERENCE_DIRECTORY_NAME = "本次人员"
"""新建引用目录时的默认名称。目录本身建在工作空间顶层。"""

FX_REFERENCE_DIR_KEY = "fx_reference_dir"
"""节点 ``extra`` 中存放 :class:`ReferenceDirSpec` 的键。"""

TARGET_KIND_ANY = "any"
TARGET_KIND_FILE = "file"
TARGET_KIND_FOLDER = "folder"
TARGET_KINDS = frozenset({TARGET_KIND_ANY, TARGET_KIND_FILE, TARGET_KIND_FOLDER})

_KIND_LABELS = {
    TARGET_KIND_ANY: "文件和文件夹",
    TARGET_KIND_FILE: "仅文件",
    TARGET_KIND_FOLDER: "仅文件夹",
}


@dataclass(frozen=True, slots=True)
class ReferenceDirSpec:
    """一张表的某一列，如何到源文件夹里找直接子项。"""

    table_node_id: str
    column: str
    source_folder_id: str
    sheet_name: str = ""
    target_kind: str = TARGET_KIND_ANY

    def as_dict(self) -> dict[str, str]:
        """写成可放进节点 ``extra`` 的扁平字典。"""
        return {
            "table_node_id": self.table_node_id,
            "column": self.column,
            "source_folder_id": self.source_folder_id,
            "sheet_name": self.sheet_name,
            "target_kind": self.target_kind if self.target_kind in TARGET_KINDS else TARGET_KIND_ANY,
        }

    def kind_label(self) -> str:
        """给界面用的匹配范围说明。"""
        return _KIND_LABELS.get(self.target_kind, _KIND_LABELS[TARGET_KIND_ANY])


def spec_from_extra(extra: dict[str, Any] | None) -> ReferenceDirSpec | None:
    """从节点 ``extra`` 解析绑定；缺字段或类型不对时返回 ``None``。"""
    if not isinstance(extra, dict):
        return None
    raw = extra.get(FX_REFERENCE_DIR_KEY)
    if not isinstance(raw, dict):
        return None
    table_node_id = str(raw.get("table_node_id") or "").strip()
    column = str(raw.get("column") or "").strip()
    source_folder_id = str(raw.get("source_folder_id") or "").strip()
    if not table_node_id or not column or not source_folder_id:
        return None
    kind = str(raw.get("target_kind") or TARGET_KIND_ANY).strip()
    if kind not in TARGET_KINDS:
        kind = TARGET_KIND_ANY
    return ReferenceDirSpec(
        table_node_id=table_node_id,
        column=column,
        source_folder_id=source_folder_id,
        sheet_name=str(raw.get("sheet_name") or "").strip(),
        target_kind=kind,
    )


def is_reference_directory(extra: dict[str, Any] | None) -> bool:
    """该节点是不是引用目录。"""
    return spec_from_extra(extra) is not None


_NAME_COLUMN_HINTS = frozenset(
    {
        "名称",
        "姓名",
        "名字",
        "文件名",
        "文件夹",
        "目录",
        "name",
        "filename",
        "file",
        "folder",
        "title",
    }
)


def suggested_directory_name(_column: str = "") -> str:
    """引用目录的默认名称。列名仍只用于匹配，不写进文件夹名。"""
    return DEFAULT_REFERENCE_DIRECTORY_NAME


def column_name_bias(column: str) -> int:
    """列名像「姓名 / 文件名」时，在匹配数相同的情况下优先选用。"""
    return 1 if column.strip().casefold() in _NAME_COLUMN_HINTS else 0


def name_key(name: str) -> str:
    """与虚拟目录同名规则一致：Windows 下忽略大小写。"""
    if sys.platform == "win32":
        return name.casefold()
    return name


@dataclass(frozen=True, slots=True)
class MatchExplanation:
    """一列名称对一个文件夹直接子项的核对结果。"""

    matched: tuple[NodeDTO, ...]
    missing: tuple[str, ...]
    nonempty_count: int

    def summary(self, *, column: str, folder_label: str, sample_limit: int = 8) -> str:
        """给创建对话框用的核对说明。只列出前几项，避免长名单撑满窗口。"""
        column_label = column.strip() or "（未选列）"
        folder = folder_label.strip() or "源文件夹"
        if self.nonempty_count == 0:
            return f"校验：列「{column_label}」里没有可匹配的名称。"
        matched_count = len(self.matched)
        missing_count = len(self.missing)
        if matched_count and not missing_count:
            head = (
                f"校验通过：列「{column_label}」的名称都能在「{folder}」中找到，共 {matched_count} 项。"
            )
        elif matched_count:
            head = (
                f"校验：列「{column_label}」有 {self.nonempty_count} 个非空单元格，"
                f"在「{folder}」中匹配到 {matched_count} 项，还有 {missing_count} 个名称没有对应项。"
            )
        else:
            head = (
                f"校验未通过：列「{column_label}」的 {self.nonempty_count} 个非空单元格"
                f"在「{folder}」中都没有对应项。请换匹配列或源文件夹。"
            )
        lines = [head]
        if matched_count:
            names = _sample_text((node.name for node in self.matched), sample_limit)
            lines.append(f"已匹配：{names}")
        if missing_count:
            names = _sample_text(self.missing, sample_limit)
            lines.append(f"未匹配：{names}")
        return "\n".join(lines)


def explain_child_matches(
    values: Sequence[str],
    children: Sequence[NodeDTO],
    target_kind: str = TARGET_KIND_ANY,
) -> MatchExplanation:
    """
    按单元格顺序核对源文件夹的直接子项，并留下没对上的名称。

    规则与 :func:`match_child_nodes` 相同：先完整名称，再不含扩展名的主名。
    空单元格跳过；同一个节点只算一次；没对上的名称按第一次出现保留。
    """
    pool = [node for node in children if _kind_matches(node, target_kind)]
    by_name: dict[str, NodeDTO] = {}
    by_stem: dict[str, NodeDTO] = {}
    for node in pool:
        by_name.setdefault(name_key(node.name), node)
        by_stem.setdefault(name_key(Path(node.name).stem), node)
    seen: set[str] = set()
    missing_seen: set[str] = set()
    matched: list[NodeDTO] = []
    missing: list[str] = []
    nonempty_count = 0
    for raw in values:
        text = str(raw).strip()
        if not text:
            continue
        nonempty_count += 1
        key = name_key(text)
        hit = by_name.get(key) or by_stem.get(key)
        if hit is None:
            if key not in missing_seen:
                missing_seen.add(key)
                missing.append(text)
            continue
        if hit.id in seen:
            continue
        seen.add(hit.id)
        matched.append(hit)
    return MatchExplanation(tuple(matched), tuple(missing), nonempty_count)


def match_child_nodes(
    values: Sequence[str],
    children: Sequence[NodeDTO],
    target_kind: str = TARGET_KIND_ANY,
) -> list[NodeDTO]:
    """
    按单元格顺序匹配源文件夹的直接子项。

    先按完整名称，再按不含扩展名的主名。空单元格跳过，同一个节点只出现一次。
    """
    return list(explain_child_matches(values, children, target_kind).matched)


def _sample_text(names: Sequence[str], limit: int) -> str:
    """把名称收成一行；超出 ``limit`` 时注明总数。"""
    items = [name for name in names if name]
    shown = items[:limit]
    text = "、".join(shown)
    if len(items) > limit:
        return f"{text} 等 {len(items)} 个"
    return text


def projection_parent_id(
    *,
    anchor_id: str,
    folder_id: str,
    top_match_ids: set[str],
    real_parent_id: str | None,
) -> str | None:
    """
    只读投影里的「上一级」。

    引用目录自己没有上一级（在这条投影路径里）。
    直接匹配到的文件夹回到引用目录，而不是它在源目录中的真实父级。
    更深的子文件夹仍沿真实父级向上，那些父级也都在投影里。
    """
    if folder_id == anchor_id:
        return None
    if folder_id in top_match_ids or not real_parent_id:
        return anchor_id
    return real_parent_id


def _kind_matches(node: NodeDTO, target_kind: str) -> bool:
    if target_kind == TARGET_KIND_FILE:
        return node.is_file
    if target_kind == TARGET_KIND_FOLDER:
        return node.is_folder
    return True


__all__ = [
    "DEFAULT_REFERENCE_DIRECTORY_NAME",
    "FX_REFERENCE_DIR_KEY",
    "TARGET_KINDS",
    "TARGET_KIND_ANY",
    "TARGET_KIND_FILE",
    "TARGET_KIND_FOLDER",
    "MatchExplanation",
    "ReferenceDirSpec",
    "column_name_bias",
    "explain_child_matches",
    "is_reference_directory",
    "match_child_nodes",
    "name_key",
    "projection_parent_id",
    "spec_from_extra",
    "suggested_directory_name",
]
