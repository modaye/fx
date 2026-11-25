"""把证件检查、信息提取写到本机的结果文件，在资源管理器里选中。"""

from __future__ import annotations

from pathlib import Path
from typing import Any

from fx.ui.shell_reveal import reveal_file_in_os_file_manager


def collect_local_output_paths(result: Any) -> list[str]:
    """
    从一次任务结果里取出本机结果文件路径。

    工作区里的结果带节点 id，不在这里返回。导航面板写到磁盘的报告和信息表才返回。
    """
    report = getattr(result, "report_local_path", None)
    if report:
        text = str(report).strip()
        return [text] if text else []
    files = getattr(result, "info_files", None) or []
    paths: list[str] = []
    for item in files:
        node_id = str(getattr(item, "node_id", "") or "").strip()
        name = str(getattr(item, "file_name", "") or "").strip()
        if node_id or not name:
            continue
        path = Path(name)
        if path.is_absolute():
            paths.append(str(path))
    return paths


def primary_local_reveal_path(paths: list[str]) -> Path | None:
    """
    完成后自动选中时用的路径。

    只有一个文件时选中该文件。多个文件落在同一目录时选中这个目录，方便一次看到全部结果。
    """
    cleaned = [Path(item) for item in paths if str(item).strip()]
    if not cleaned:
        return None
    if len(cleaned) == 1:
        return cleaned[0]
    parents = {item.parent for item in cleaned}
    if len(parents) == 1:
        return next(iter(parents))
    return cleaned[0]


def reveal_local_outputs(paths: list[str]) -> None:
    """在文件资源管理器中选中主要结果。没有路径时什么也不做。"""
    target = primary_local_reveal_path(paths)
    if target is None:
        return
    reveal_file_in_os_file_manager(target)


__all__ = [
    "collect_local_output_paths",
    "primary_local_reveal_path",
    "reveal_local_outputs",
]
