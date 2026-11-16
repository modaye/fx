"""本机路径选择：多文件（系统对话框）与多文件夹。

多文件夹是这里的难点，两条路各有短板：

* ``QFileDialog`` 的**原生**模式界面完整（快速访问、最近、新建文件夹、搜索、
  网络位置都有），但 ``Directory`` 模式只设置 ``FOS_PICKFOLDERS``，无法多选；
* ``QFileDialog`` 的**非原生**模式可以多选，但侧边栏是 Qt 手绘的静态列表。

因此多文件夹优先走 :class:`NativeFolderPicker`——直接调用 Qt 原生对话框背后的
``IFileOpenDialog``，叠加 ``FOS_ALLOWMULTISELECT``，界面与系统「打开」对话框一致；
原生不可用（非 Windows、COM 失败、系统吞掉多选位）时才回退到下面的 Qt 实现。

注意：回退实现里 ``QFileDialog`` 同时存在多个视图——侧边栏 ``sidebar``、图标视图
``listView``，以及默认详情视图 ``treeView``。``findChild(QListView)`` 命中的往往是
不可见的无名视图，必须按对象名找到当前正在显示的那个，否则多选设置不生效。
"""

from __future__ import annotations

from pathlib import Path

from loguru import logger
from PySide6.QtWidgets import (
    QAbstractItemView,
    QFileDialog,
    QFileSystemModel,
    QListView,
    QTreeView,
    QWidget,
)

from fx.ui.dialogs.native_folder_picker import NativeFolderPicker, dedupe_paths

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

    优先使用系统原生对话框（功能最完整），失败时回退到 Qt 自带实现。

    返回去重后的绝对路径列表；用户取消时返回空列表。
    """
    home = Path.home() if start_dir is None else Path(start_dir)
    native = _pick_folders_native(parent, title, home)
    if native is not None:
        return native
    return _pick_folders_qt(parent, title, home)


def _pick_folders_native(
    parent: QWidget | None,
    title: str,
    start_dir: Path,
) -> list[Path] | None:
    """调用 Win32 原生多选文件夹对话框；当前环境不支持时返回 ``None``。"""
    try:
        return NativeFolderPicker(
            owner=_owner_handle(parent),
            title=title,
            start_dir=start_dir,
        ).show()
    except Exception:  # noqa: BLE001 - 任何异常都不该阻断选择流程
        logger.warning("原生文件夹对话框不可用，回退 Qt 实现", exc_info=True)
        return None


def _owner_handle(parent: QWidget | None) -> int | None:
    """取父窗口的原生句柄，让对话框保持模态并居中于主窗口。"""
    if parent is None:
        return None
    try:
        return int(parent.window().winId()) or None
    except Exception:  # noqa: BLE001 - 无窗口句柄时退化为无宿主对话框
        logger.debug("无法获取父窗口句柄", exc_info=True)
        return None


def _pick_folders_qt(parent: QWidget | None, title: str, start_dir: Path) -> list[Path]:
    """Qt 自带对话框的多选文件夹实现（原生实现的回退路径）。"""
    dialog = QFileDialog(parent, title, str(start_dir))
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
    """去重并保持用户选择顺序（保留旧名称以兼容既有调用与测试）。"""
    return dedupe_paths(raw)
