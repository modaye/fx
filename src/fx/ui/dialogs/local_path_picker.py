"""本机路径选择：多文件（系统对话框）。"""

from __future__ import annotations

from pathlib import Path

from PySide6.QtWidgets import QFileDialog, QWidget


def pick_local_files(
    parent: QWidget | None,
    title: str,
    *,
    start_dir: str | Path | None = None,
    file_filter: str = "所有文件 (*)",
) -> list[Path]:
    """打开系统文件对话框，可多选文件。"""
    home = str(Path.home()) if start_dir is None else str(start_dir)
    paths, _ = QFileDialog.getOpenFileNames(parent, title, home, file_filter)
    return [Path(p) for p in paths if p]


__all__ = ["pick_local_files"]
