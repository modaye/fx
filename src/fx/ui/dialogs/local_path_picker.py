"""本机路径选择：多文件（系统对话框）与多文件夹。

系统原生文件夹对话框（``getExistingDirectory``）一次只能选一个目录，而且会忽略
Qt 侧的选择模式设置。这里改用非原生 ``QFileDialog`` 并**显式**把文件列表视图切到
多选，才能按住 Ctrl/Shift 勾选多个文件夹。

注意：``QFileDialog`` 内部同时存在多个视图——侧边栏 ``sidebar``、图标视图
``listView``，以及默认详情视图 ``treeView``。``findChild(QListView)`` 命中的往往是
不可见的无名视图，必须按对象名找到当前正在显示的那个，否则多选设置不生效。
"""

from __future__ import annotations

from pathlib import Path

from PySide6.QtWidgets import (
    QAbstractItemView,
    QFileDialog,
    QFileSystemModel,
    QListView,
    QTreeView,
    QWidget,
)

__all__ = ["pick_local_files", "pick_local_folders"]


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


def pick_local_folders(
    parent: QWidget | None,
    title: str,
    *,
    start_dir: str | Path | None = None,
) -> list[Path]:
    """
    打开文件夹对话框，可**多选**目录。

    返回去重后的绝对路径列表；用户取消时返回空列表。
    """
    home = str(Path.home()) if start_dir is None else str(start_dir)
    dialog = QFileDialog(parent, title, home)
    # 必须用非原生对话框，否则以下所有 Qt 侧设置都会被系统对话框忽略。
    dialog.setOption(QFileDialog.Option.DontUseNativeDialog, True)
    dialog.setOption(QFileDialog.Option.ReadOnly, False)
    dialog.setFileMode(QFileDialog.FileMode.Directory)
    # 详情模式（树形）下也能多选文件夹，且比图标模式更易辨认路径。
    dialog.setViewMode(QFileDialog.ViewMode.Detail)
    # 必须在 setFileMode 之后：Qt 在 setFileMode 内部会把视图重置为单选。
    _enable_multi_selection(dialog)

    if dialog.exec() != QFileDialog.DialogCode.Accepted:
        return []
    return _dedupe_paths(_accepted_folders(dialog))


def _enable_multi_selection(dialog: QFileDialog) -> None:
    """
    把「当前显示的文件列表视图」切到多选。

    ``QFileDialog::setFileMode`` 对 ``Directory`` 模式硬编码为
    ``SingleSelection``（只有 ``ExistingFiles`` 才给 ``ExtendedSelection``），
    必须在它之后覆盖。``QFileDialog`` 同时持有 ``sidebar``、``listView``（图标视图）
    与 ``treeView``（详情视图）等多个视图，按对象名逐个设置才可靠；
    ``findChild(QListView)`` 会命中不可见的无名视图，不能用来判断。
    """
    for view in (
        dialog.findChild(QTreeView, "treeView"),
        dialog.findChild(QListView, "listView"),
    ):
        if view is not None:
            view.setSelectionMode(QAbstractItemView.SelectionMode.ExtendedSelection)


def _accepted_folders(dialog: QFileDialog) -> list[str]:
    """
    取用户确认的目录列表。

    ``Directory`` 模式下 ``selectedFiles()`` 通常只返回一个当前目录；多选时以
    选择模型里的 ``filePath`` 为准，缺失时再回退到 ``selectedFiles()``。
    """
    paths: list[str] = []
    for view in (
        dialog.findChild(QTreeView, "treeView"),
        dialog.findChild(QListView, "listView"),
    ):
        if view is None:
            continue
        selection = view.selectionModel()
        if selection is None:
            continue
        for index in selection.selectedRows(0):
            file_path = index.data(QFileSystemModel.FilePathRole)
            if file_path:
                paths.append(str(file_path))
    if not paths:
        return list(dialog.selectedFiles())
    return paths


def _dedupe_paths(raw: list[str]) -> list[Path]:
    """去重并保持用户选择顺序。"""
    seen: set[str] = set()
    out: list[Path] = []
    for item in raw:
        text = str(item).strip()
        if not text:
            continue
        p = Path(text)
        key = str(p.resolve()) if p.exists() else str(p)
        if key in seen:
            continue
        seen.add(key)
        out.append(p)
    return out
