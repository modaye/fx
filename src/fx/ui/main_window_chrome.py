"""主窗口的菜单与主工具栏装配。

装配层只负责「有哪些动作项、接到哪个入口」；导入队列、工作空间管理、设置项与文档 Tab
各自由自己的控制器实现，本模块通过 :class:`ChromeDeps` 拿到它们的入口，不持有任何业务状态。
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass

from PySide6.QtCore import QSize, Qt
from PySide6.QtGui import QAction, QKeySequence
from PySide6.QtWidgets import QApplication, QMainWindow, QToolBar

from fx.ui.document_area import DocumentAreaController
from fx.ui.local_import_controller import LocalImportController
from fx.ui.settings_actions import SettingsActions
from fx.ui.workspace_actions import WorkspaceActions
from fx.ui.workspace_filter_box import WorkspaceFilterBox

__all__ = ["ChromeDeps", "MainWindowChrome"]


@dataclass(frozen=True, slots=True)
class ChromeDeps:
    """菜单与工具栏需要的宿主入口。"""

    window: QMainWindow
    imports: LocalImportController
    workspace_actions: WorkspaceActions
    settings: SettingsActions
    document_area: DocumentAreaController
    refresh_tree: Callable[[], None]
    show_about: Callable[[], None]
    open_navigation_tab: Callable[[], None]


class MainWindowChrome:
    """构建「文件/工作空间/视图/设置/帮助」菜单与主工具栏。"""

    def __init__(self, deps: ChromeDeps) -> None:
        self._window = deps.window
        self._imports = deps.imports
        self._workspace_actions = deps.workspace_actions
        self._settings = deps.settings
        self._docs = deps.document_area
        self._refresh_tree = deps.refresh_tree
        self._show_about = deps.show_about
        self._open_navigation_tab = deps.open_navigation_tab

    def build_menus(self) -> None:
        from fx.ui.icons import Icons

        bar = self._window.menuBar()
        file_menu = bar.addMenu("文件")

        act_import_files = QAction(Icons.import_file(), "导入文件…", self._window)
        act_import_files.setShortcut(QKeySequence("Ctrl+Alt+I"))
        act_import_files.setStatusTip("从本机多选文件导入到当前树选中文件夹；未选文件夹时导入到工作空间根目录")
        act_import_files.triggered.connect(self._imports.import_files)
        file_menu.addAction(act_import_files)

        act_import_data = QAction(Icons.data_file(), "导入数据…", self._window)
        act_import_data.setShortcut(QKeySequence("Ctrl+Alt+D"))
        act_import_data.setStatusTip("预览并导入数据文件（Excel 整本 + 可选可见 sheet；其它格式原样复制）")
        act_import_data.triggered.connect(self._imports.import_data_files)
        file_menu.addAction(act_import_data)

        act_import_folder = QAction(Icons.import_folder(), "导入文件夹…", self._window)
        act_import_folder.setShortcut(QKeySequence("Ctrl+Alt+F"))
        act_import_folder.setStatusTip("将本机文件夹内容递归导入到当前树选中文件夹；未选文件夹时导入到工作空间根目录")
        act_import_folder.triggered.connect(self._imports.import_folder)
        file_menu.addAction(act_import_folder)

        file_menu.addSeparator()

        act_quit = QAction("退出", self._window)
        act_quit.triggered.connect(QApplication.instance().quit)  # type: ignore[union-attr]
        file_menu.addAction(act_quit)

        ws_menu = bar.addMenu("工作空间")
        ws_menu.addAction("新建工作空间…", self._workspace_actions.new_workspace)
        ws_menu.addAction("切换工作空间…", self._workspace_actions.switch_workspace)
        ws_menu.addAction("删除当前工作空间…", self._workspace_actions.delete_current_workspace)
        ws_menu.addSeparator()
        ws_menu.addAction("导出工作空间备份…", self._workspace_actions.export_backup)
        ws_menu.addAction("导入工作空间备份…", self._workspace_actions.import_backup)

        view_menu = bar.addMenu("视图")
        act_split_right = QAction("左右分栏", self._window)
        act_split_right.setShortcut(QKeySequence("Ctrl+\\"))
        act_split_right.setStatusTip("左右拆成两栏；尚未分栏时把当前页移到右侧")
        act_split_right.triggered.connect(self._docs.split_horizontal)
        view_menu.addAction(act_split_right)

        act_split_down = QAction("上下分栏", self._window)
        act_split_down.setShortcut(QKeySequence("Ctrl+Alt+\\"))
        act_split_down.setStatusTip("上下拆成两栏；尚未分栏时把当前页移到下侧")
        act_split_down.triggered.connect(self._docs.split_vertical)
        view_menu.addAction(act_split_down)

        act_move = QAction("将当前页移到另一侧", self._window)
        act_move.setShortcut(QKeySequence("Ctrl+Alt+Right"))
        act_move.setStatusTip("把当前页移到另一栏；同一节点仍只保留一份视图")
        act_move.triggered.connect(self._open_current_in_other_pane)
        view_menu.addAction(act_move)

        act_toggle = QAction("切换分栏方向", self._window)
        act_toggle.setStatusTip("在左右分栏与上下分栏之间切换")
        act_toggle.triggered.connect(self._docs.toggle_split_orientation)
        view_menu.addAction(act_toggle)

        act_close_split = QAction("关闭分栏", self._window)
        act_close_split.setStatusTip("把另一栏的页移回主栏，回到单栏")
        act_close_split.triggered.connect(self._docs.close_split)
        view_menu.addAction(act_close_split)

        view_menu.addSeparator()
        act_focus_primary = QAction("聚焦主栏", self._window)
        act_focus_primary.setShortcut(QKeySequence("Ctrl+1"))
        act_focus_primary.triggered.connect(self._docs.focus_primary_group)
        view_menu.addAction(act_focus_primary)

        act_focus_secondary = QAction("聚焦另一栏", self._window)
        act_focus_secondary.setShortcut(QKeySequence("Ctrl+2"))
        act_focus_secondary.triggered.connect(self._docs.focus_secondary_group)
        view_menu.addAction(act_focus_secondary)

        settings_menu = bar.addMenu("设置")
        self._settings.add_menu_items(settings_menu)

        help_menu = bar.addMenu("帮助")
        help_menu.addAction("关于 FX…", self._show_about)

    def _open_current_in_other_pane(self) -> None:
        current = self._docs.current_tab()
        if current is None:
            return
        self._docs.move_tab_to_other_pane(current)

    def build_toolbar(self) -> None:
        """快捷入口：与导航面板/菜单能力对应的常用操作。"""
        from fx.ui.icons import Icons

        tb = QToolBar("主工具栏", self._window)
        tb.setObjectName("MainToolBar")
        tb.setMovable(True)
        tb.setIconSize(QSize(18, 18))
        tb.setToolButtonStyle(Qt.ToolButtonStyle.ToolButtonTextBesideIcon)
        self._window.addToolBar(tb)

        a_imp = QAction(Icons.import_file(), "导入文件", self._window)
        a_imp.setToolTip("多选本机文件导入到当前树选中文件夹；未选文件夹时导入到工作空间根（Ctrl+Alt+I）")
        a_imp.triggered.connect(self._imports.import_files)
        tb.addAction(a_imp)

        a_dir = QAction(Icons.import_folder(), "导入文件夹", self._window)
        a_dir.setToolTip("导入文件夹到当前树选中文件夹；未选文件夹时导入到工作空间根（Ctrl+Alt+F）")
        a_dir.triggered.connect(self._imports.import_folder)
        tb.addAction(a_dir)

        a_data = QAction(Icons.data_file(), "导入数据", self._window)
        a_data.setToolTip("预览并导入数据文件（Ctrl+Alt+D）")
        a_data.triggered.connect(self._imports.import_data_files)
        tb.addAction(a_data)

        tb.addSeparator()
        a_ref = QAction(Icons.refresh(), "刷新树", self._window)
        a_ref.setToolTip("重建左侧目录树（F5）")
        a_ref.triggered.connect(self._refresh_tree)
        tb.addAction(a_ref)

        tb.addSeparator()
        a_tasks = QAction(Icons.batch_generation_tasks(), "任务中心", self._window)
        a_tasks.setToolTip("打开任务中心（批量生成、模板标记校验、Word 文件校验等任务的逐行/逐文件结果）")
        a_tasks.triggered.connect(lambda: self._docs.open_task_center_tab())
        tb.addAction(a_tasks)

        a_nav = QAction(Icons.navigation_panel(), "导航面板", self._window)
        a_nav.setToolTip("切换到导航面板页（快捷入口）")
        a_nav.triggered.connect(self._open_navigation_tab)
        tb.addAction(a_nav)

        tb.addSeparator()
        a_split_right = QAction(Icons.split_right(), "左右分栏", self._window)
        a_split_right.setToolTip("左右拆成两栏（Ctrl+\\）")
        a_split_right.triggered.connect(self._docs.split_horizontal)
        tb.addAction(a_split_right)

        a_split_down = QAction(Icons.split_down(), "上下分栏", self._window)
        a_split_down.setToolTip("上下拆成两栏（Ctrl+Alt+\\）")
        a_split_down.triggered.connect(self._docs.split_vertical)
        tb.addAction(a_split_down)

        tb.addSeparator()
        tb.addWidget(WorkspaceFilterBox(self._window, self._window))
