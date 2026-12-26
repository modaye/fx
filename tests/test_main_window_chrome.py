"""主窗口菜单与工具栏装配：动作项文本、顺序与回调接线的回归（用桩协作者，不建整窗）。"""

from __future__ import annotations

import pytest
from PySide6.QtGui import QAction
from PySide6.QtWidgets import QApplication, QMainWindow, QMenu, QToolBar

from fx.ui.main_window_chrome import ChromeDeps, MainWindowChrome
from fx.ui.workspace_filter_box import WorkspaceFilterBox


class _Rig:
    """一套「真窗口 + 桩协作者」组合：记录每个动作项被触发后到达的入口。"""

    def __init__(self, qapp) -> None:  # noqa: ARG001
        self.window = QMainWindow()
        self.imports: list[str] = []
        self.workspace_actions: list[str] = []
        self.settings_menus: list[QMenu] = []
        self.task_center_focus: list[str | None] = []
        self.events: list[str] = []
        self._builder = MainWindowChrome(
            ChromeDeps(
                window=self.window,
                imports=self,  # type: ignore[arg-type]
                workspace_actions=self,  # type: ignore[arg-type]
                settings=self,  # type: ignore[arg-type]
                document_area=self,  # type: ignore[arg-type]
                refresh_tree=lambda: self.events.append("refresh_tree"),
                show_about=lambda: self.events.append("show_about"),
                open_navigation_tab=lambda: self.events.append("open_navigation_tab"),
            )
        )
        self._builder.build_menus()
        self._builder.build_toolbar()

    def import_files(self) -> None:
        self.imports.append("import_files")

    def import_data_files(self) -> None:
        self.imports.append("import_data_files")

    def import_folder(self) -> None:
        self.imports.append("import_folder")

    def new_workspace(self) -> None:
        self.workspace_actions.append("new_workspace")

    def switch_workspace(self) -> None:
        self.workspace_actions.append("switch_workspace")

    def delete_current_workspace(self) -> None:
        self.workspace_actions.append("delete_current_workspace")

    def export_backup(self) -> None:
        self.workspace_actions.append("export_backup")

    def import_backup(self) -> None:
        self.workspace_actions.append("import_backup")

    def add_menu_items(self, menu: QMenu) -> None:
        self.settings_menus.append(menu)

    def open_task_center_tab(self, focus_task_id: str | None = None) -> None:
        self.task_center_focus.append(focus_task_id)

    def split_horizontal(self) -> None:
        self.events.append("split_horizontal")

    def split_vertical(self) -> None:
        self.events.append("split_vertical")

    def toggle_split_orientation(self) -> None:
        self.events.append("toggle_split_orientation")

    def close_split(self) -> None:
        self.events.append("close_split")

    def focus_primary_group(self) -> None:
        self.events.append("focus_primary_group")

    def focus_secondary_group(self) -> None:
        self.events.append("focus_secondary_group")

    def current_tab(self) -> None:
        return None

    def move_tab_to_other_pane(self, widget: object) -> None:
        self.events.append("move_tab_to_other_pane")

    def dispose(self) -> None:
        self.window.deleteLater()
        QApplication.processEvents()

    def menu_titles(self) -> list[str]:
        return [act.text() for act in self.window.menuBar().actions()]

    def menu(self, title: str) -> QMenu:
        """按标题取顶层菜单：``findChildren`` 返回的是 C++ 持有的包装，比 ``action.menu()`` 稳。"""
        for m in self.window.findChildren(QMenu):
            if m.title() == title:
                return m
        raise AssertionError(f"缺少菜单：{title}")

    def toolbar(self) -> QToolBar:
        tb = self.window.findChild(QToolBar, "MainToolBar")
        assert isinstance(tb, QToolBar)
        return tb


@pytest.fixture
def rig(qapp) -> _Rig:  # noqa: ARG001
    built = _Rig(qapp)
    yield built
    built.dispose()


def _action(owner: QMenu | QToolBar, text: str) -> QAction:
    for act in owner.actions():
        if not act.isSeparator() and act.text() == text:
            return act
    raise AssertionError(f"缺少动作项：{text}")


class TestMenus:
    def test_top_level_menu_titles(self, rig: _Rig) -> None:
        assert rig.menu_titles() == ["文件", "工作空间", "视图", "设置", "帮助"]

    def test_file_menu_items_and_shortcuts(self, rig: _Rig) -> None:
        menu = rig.menu("文件")
        assert [a.text() for a in menu.actions()] == [
            "导入文件…",
            "导入数据…",
            "导入文件夹…",
            "",
            "退出",
        ]
        assert _action(menu, "导入文件…").shortcut().toString() == "Ctrl+Alt+I"
        assert _action(menu, "导入数据…").shortcut().toString() == "Ctrl+Alt+D"
        assert _action(menu, "导入文件夹…").shortcut().toString() == "Ctrl+Alt+F"

    def test_file_menu_import_actions_call_import_controller(self, rig: _Rig) -> None:
        menu = rig.menu("文件")
        _action(menu, "导入文件…").trigger()
        _action(menu, "导入数据…").trigger()
        _action(menu, "导入文件夹…").trigger()
        assert rig.imports == ["import_files", "import_data_files", "import_folder"]

    def test_about_and_settings_menu(self, rig: _Rig) -> None:
        _action(rig.menu("帮助"), "关于 FX…").trigger()
        assert [m.title() for m in rig.settings_menus] == ["设置"]
        assert rig.events == ["show_about"]

    def test_workspace_menu_calls_registry_actions_in_order(self, rig: _Rig) -> None:
        menu = rig.menu("工作空间")
        for text in (
            "新建工作空间…",
            "切换工作空间…",
            "删除当前工作空间…",
            "导出工作空间备份…",
            "导入工作空间备份…",
        ):
            _action(menu, text).trigger()
        assert rig.workspace_actions == [
            "new_workspace",
            "switch_workspace",
            "delete_current_workspace",
            "export_backup",
            "import_backup",
        ]

    def test_view_menu_split_actions(self, rig: _Rig) -> None:
        menu = rig.menu("视图")
        assert [a.text() for a in menu.actions()] == [
            "左右分栏",
            "上下分栏",
            "将当前页移到另一侧",
            "切换分栏方向",
            "关闭分栏",
            "",
            "聚焦主栏",
            "聚焦另一栏",
        ]
        assert _action(menu, "左右分栏").shortcut().toString() == "Ctrl+\\"
        assert _action(menu, "上下分栏").shortcut().toString() == "Ctrl+Alt+\\"
        assert _action(menu, "聚焦主栏").shortcut().toString() == "Ctrl+1"
        assert _action(menu, "聚焦另一栏").shortcut().toString() == "Ctrl+2"
        _action(menu, "左右分栏").trigger()
        _action(menu, "上下分栏").trigger()
        _action(menu, "将当前页移到另一侧").trigger()
        _action(menu, "切换分栏方向").trigger()
        _action(menu, "关闭分栏").trigger()
        _action(menu, "聚焦主栏").trigger()
        _action(menu, "聚焦另一栏").trigger()
        assert rig.events == [
            "split_horizontal",
            "split_vertical",
            "toggle_split_orientation",
            "close_split",
            "focus_primary_group",
            "focus_secondary_group",
        ]


class TestToolbar:
    def test_toolbar_button_style_and_order(self, rig: _Rig) -> None:
        tb = rig.toolbar()
        assert tb.isMovable()
        assert tb.iconSize().width() == 18 and tb.iconSize().height() == 18
        texts = [a.text() for a in tb.actions() if a.text()]
        assert texts == [
            "导入文件",
            "导入文件夹",
            "导入数据",
            "刷新树",
            "任务中心",
            "导航面板",
            "左右分栏",
            "上下分栏",
        ]
        assert len([a for a in tb.actions() if a.isSeparator()]) == 4

    def test_toolbar_tooltips(self, rig: _Rig) -> None:
        tb = rig.toolbar()
        assert _action(tb, "导入数据").toolTip() == "预览并导入数据文件（Ctrl+Alt+D）"
        assert _action(tb, "刷新树").toolTip() == "重建左侧目录树（F5）"

    def test_toolbar_routes_to_callbacks_and_document_area(self, rig: _Rig) -> None:
        tb = rig.toolbar()
        for text in ("导入文件", "导入文件夹", "导入数据"):
            _action(tb, text).trigger()
        _action(tb, "刷新树").trigger()
        _action(tb, "任务中心").trigger()
        _action(tb, "导航面板").trigger()
        _action(tb, "左右分栏").trigger()
        _action(tb, "上下分栏").trigger()
        assert rig.imports == ["import_files", "import_folder", "import_data_files"]
        assert rig.events == [
            "refresh_tree",
            "open_navigation_tab",
            "split_horizontal",
            "split_vertical",
        ]
        assert rig.task_center_focus == [None]

    def test_toolbar_hosts_workspace_filter_box(self, rig: _Rig) -> None:
        assert isinstance(rig.window.findChild(WorkspaceFilterBox), WorkspaceFilterBox)
