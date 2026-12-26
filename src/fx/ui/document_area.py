"""内容区（右侧多 Tab 文档区）生命周期。

主窗口只负责装配与左树；「某个节点对应哪个 Tab、Tab 何时新建或复用、删除/重命名节点后
哪些 Tab 要关闭或改名」集中在 :class:`DocumentAreaController`，使这部分逻辑脱离 MainWindow
也能单独测试。
"""

from __future__ import annotations

from collections.abc import Callable
from pathlib import Path
from typing import Protocol, runtime_checkable

from PySide6.QtCore import Qt
from PySide6.QtWidgets import QMessageBox, QTabWidget, QWidget
from loguru import logger

from fx.core.document.excel.metadata import is_workbook_extension
from fx.ui.document_area_deps import DocumentAreaDeps
from fx.ui.document_area_keys import (
    TAB_KEY_NAVIGATION,
    TAB_KEY_PROPERTY,
    export_tab_key,
    folder_tab_key,
    node_id_for_tab_key,
    preview_tab_key,
)
from fx.ui.document_tab_groups import DocumentTabGroups
from fx.ui.document_tab_open import DocumentTabOpener
from fx.ui.reference_table_watch import watch_spreadsheet_tab
from fx.ui.tabs import (
    FolderBrowseTab,
    GenerationTaskCenterTab,
    SpecialTabProvider,
    SpreadsheetTab,
    TabOpenContext,
)
from fx.features.map.presentation.sheet_session import drop_session, session_for
from fx.features.cad.presentation.dwg_preview_tab import DwgPreviewTab
from fx.features.map.presentation.export_tab import OvitalMapExportTab
from fx.features.map.presentation.preview_tab import OvitalMapPreviewTab
from fx.ui.tabs.text_editor_tab import TextEditorTab
from fx.ui.welcome_tab import NavigationPanelTab


@runtime_checkable
class PreparableTab(Protocol):
    """需要在前台销毁前释放后台资源（工作线程、外部临时文件登记）的 Tab。"""

    def prepare_destroy(self) -> None: ...


class DocumentAreaController:
    """持有内容区 ``QTabWidget`` 并管理其中全部 Tab 的生命周期。"""

    def __init__(self, deps: DocumentAreaDeps) -> None:
        self._deps = deps
        self._host = deps.host
        self._workspace = deps.workspace
        self._status_bar = deps.status_bar
        self._groups = DocumentTabGroups()
        self._tabs = self._groups.primary
        self._groups.close_requested.connect(self._on_group_close_requested)
        self._groups.tab_move_requested.connect(self._on_tab_move_requested)
        self._groups.split_requested.connect(self._on_split_requested)
        self._groups.move_to_other_requested.connect(self._on_move_to_other_requested)
        self._groups.close_split_requested.connect(self.close_split)
        self._groups.toggle_orientation_requested.connect(self.toggle_split_orientation)
        self._opener = DocumentTabOpener(deps, self)
        self.add_navigation_tab()

    @property
    def tabs(self) -> QTabWidget:
        """主栏标签组。默认单栏时，现有测试仍通过它查看内容页。"""
        return self._tabs

    @property
    def content_widget(self) -> QWidget:
        """放入主窗口左右分栏的内容区控件。"""
        return self._groups

    def tab_groups(self) -> list[QTabWidget]:
        """当前全部标签组，主栏在前。"""
        return self._groups.groups()

    def current_tab(self) -> QWidget | None:
        """当前焦点栏里正在显示的页；主窗口的「保存当前页」据此分派。"""
        return self._groups.focused.currentWidget()

    def split_horizontal(self) -> None:
        """左右分栏。尚未拆开时把当前内容页移到新栏，便于立刻对照。"""
        self._split_editor(Qt.Orientation.Horizontal)

    def split_vertical(self) -> None:
        """上下分栏。尚未拆开时把当前内容页移到新栏，便于立刻对照。"""
        self._split_editor(Qt.Orientation.Vertical)

    def toggle_split_orientation(self) -> None:
        """在左右与上下之间切换。尚未分栏时按另一方向拆开。"""
        current = self._groups.splitter.orientation()
        flipped = (
            Qt.Orientation.Vertical
            if current == Qt.Orientation.Horizontal
            else Qt.Orientation.Horizontal
        )
        self._split_editor(flipped)

    def close_split(self) -> None:
        """把第二栏的页移回主栏并收回成一栏。"""
        secondary = self._groups.secondary
        if secondary is None:
            return
        while secondary.count():
            widget = secondary.widget(0)
            if widget is None:
                break
            self._move_widget(widget, secondary, self._tabs)
        self._groups.collapse_secondary_if_empty()
        self._groups.set_focused(self._tabs)

    def focus_primary_group(self) -> None:
        """把焦点放到主栏当前页。"""
        self._groups.set_focused(self._tabs)
        current = self._tabs.currentWidget()
        if current is not None:
            current.setFocus(Qt.FocusReason.ShortcutFocusReason)

    def focus_secondary_group(self) -> None:
        """把焦点放到第二栏当前页。尚未分栏时不做任何事。"""
        secondary = self._groups.secondary
        if secondary is None:
            return
        self._groups.set_focused(secondary)
        current = secondary.currentWidget()
        if current is not None:
            current.setFocus(Qt.FocusReason.ShortcutFocusReason)

    def _split_editor(self, orientation: Qt.Orientation) -> None:
        already_split = self._groups.secondary is not None
        current = self.current_tab()
        self._groups.split(orientation)
        if already_split:
            return
        if current is not None and not isinstance(current, NavigationPanelTab):
            self.move_tab_to_other_pane(current)
            return
        secondary = self._groups.secondary
        if secondary is not None:
            self._groups.set_focused(secondary)

    def open_node_in_other_pane(self, node_id: str) -> None:
        """
        在另一侧打开节点。

        同一节点已打开时把它移到另一栏并聚焦，不复制第二份视图。
        """
        existing = self._find_widget_by_node(node_id)
        if existing is not None:
            source = self._groups.find_group(existing)
            if source is None:
                return
            target = self._groups.other_group(source)
            if source is target:
                self._focus_widget(existing)
                return
            self._move_widget(existing, source, target)
            return
        other = self._groups.other_group(self._groups.focused)
        self._groups.set_focused(other)
        self.open_node(node_id)

    def move_tab_to_other_pane(self, widget: QWidget) -> None:
        """把已打开的标签移到另一栏。导航页不能移动。"""
        if isinstance(widget, NavigationPanelTab):
            return
        source = self._groups.find_group(widget)
        if source is None:
            return
        target = self._groups.other_group(source)
        self._move_widget(widget, source, target)

    @property
    def _window(self) -> QWidget:
        """对话框父窗口（未保存提示、批量生成占用提示）。"""
        return self._host.widget()

    # -- 装配 --
    def reset(self) -> bool:
        """切换工作空间：先按关页规则停线程、询问未保存，再放回导航面板页。

        Returns:
            ``False`` 表示用户取消关闭某个脏页签，调用方应中止切换。
        """
        if not self.close_all_tabs():
            return False
        for group in list(self.tab_groups()):
            while group.count():
                widget = group.widget(0)
                group.removeTab(0)
                if widget is not None:
                    self._prepare_for_removal(widget)
                    widget.deleteLater()
        self._groups.collapse_secondary_if_empty()
        self.add_navigation_tab()
        return True

    def add_navigation_tab(self) -> None:
        panel = NavigationPanelTab(self._deps.signals, self._tabs)
        panel.setProperty(TAB_KEY_PROPERTY, TAB_KEY_NAVIGATION)
        self._tabs.addTab(panel, "导航")
        bar = self._tabs.tabBar()
        bar.setTabButton(0, bar.ButtonPosition.RightSide, None)

    # -- 打开 / 聚焦 --
    def open_node(self, node_id: str) -> None:
        """树或文件夹表触发：文件夹打开浏览 Tab，文件走特殊预览或系统默认程序。"""
        self._opener.open_node(node_id)

    def open_folder_tab(self, folder_id: str, *, projection_anchor: str | None = None) -> None:
        """打开或聚焦某文件夹的浏览 Tab。"""
        self._opener.open_folder_tab(folder_id, projection_anchor=projection_anchor)

    def open_projection_folder(self, anchor_id: str, folder_id: str) -> None:
        """在引用目录的只读投影里打开一个文件夹。"""
        self._opener.open_folder_tab(folder_id, projection_anchor=anchor_id)

    def open_special_tab(self, ctx: TabOpenContext, prov: SpecialTabProvider) -> None:
        """打开或聚焦由特殊预览注册提供的预览 Tab。"""
        self._opener.open_special_tab(ctx, prov)

    def find_map_tab(self, node_id: str) -> OvitalMapPreviewTab | None:
        """已打开的地图预览页。还没打开时返回 ``None``。"""
        key = preview_tab_key(node_id)
        for _group, _index, widget in self._groups.iter_widgets():
            if isinstance(widget, OvitalMapPreviewTab) and widget.property(TAB_KEY_PROPERTY) == key:
                return widget
        return None

    def open_map_export_tab(
        self,
        node_id: str,
        viewport: tuple[float, float, float, float] | None = None,
        corners: tuple[tuple[float, float], ...] | None = None,
    ) -> OvitalMapExportTab | None:
        """
        打开或聚焦这份地图的出图页。

        地图页还没打开时先打开地图页。``viewport`` 为空表示整图。
        ``corners`` 是屏幕框选四角的世界坐标；走廊放平时按它裁斜框。
        """
        if self._workspace.catalog is None:
            return None
        self.open_node(node_id)
        session = session_for(node_id)
        session.viewport = viewport
        session.viewport_quad = corners if corners else None
        key = export_tab_key(node_id)
        for group, index, widget in self._groups.iter_widgets():
            if isinstance(widget, OvitalMapExportTab) and widget.property(TAB_KEY_PROPERTY) == key:
                widget.apply_viewport(viewport, corners)
                group.setCurrentIndex(index)
                self._groups.set_focused(group)
                return widget
        vfs = self._workspace.require_vfs()
        tab = OvitalMapExportTab(node_id, vfs, self._host)
        tab.setProperty(TAB_KEY_PROPERTY, key)
        name = self._node_label(node_id)
        target = self._groups.focused
        target.addTab(tab, f"{name} · 出图")
        target.setCurrentWidget(tab)
        tab.apply_viewport(viewport, corners)
        return tab

    def focus_map_tab(self, node_id: str, *, begin_select: bool = False) -> None:
        """切回地图页。``begin_select`` 为真时进入框选。"""
        self.open_node(node_id)
        tab = self.find_map_tab(node_id)
        if tab is None:
            return
        self._focus_widget(tab)
        if begin_select:
            tab.begin_region_select()

    def open_excel_sheet_tab(self, workbook_id: str, sheet_name: str) -> None:
        """树中虚拟 sheet 行：打开工作簿并定位到指定工作表。"""
        self._opener.open_excel_sheet_tab(workbook_id, sheet_name)

    def replace_spreadsheet_preview_sheet(self, old: SpreadsheetTab, sheet_name: str) -> None:
        """
        用新的 :class:`~fx.ui.tabs.spreadsheet_tab.SpreadsheetTab` 原位替换预览页并加载指定工作表。

        与在同一 ``QTableView`` 上反复 ``_load_sheet`` 相比，列宽与表头状态不会跨表「串味」。
        """
        if self._workspace.catalog is None:
            return
        if (
            old.last_committed_sheet == sheet_name
            and old.has_loaded_rows
            and old.current_sheet_name == sheet_name
        ):
            return
        if old.is_batch_generation_running() or old.is_goal_seek_running():
            QMessageBox.information(
                self._window,
                "请稍候",
                "批量生成或变量求解进行中，请待任务完成或取消后再切换工作表。",
            )
            old.revert_sheet_combo_to_committed()
            return
        group = self._groups.find_group(old)
        if group is None:
            return
        idx = group.indexOf(old)
        vfs = self._workspace.require_vfs()
        node_id = old.node_id
        tab_key = old.property(TAB_KEY_PROPERTY)
        file_fmt = old.file_format
        file_name = old.file_name
        pinned = old.is_workbook_sheet_pinned()
        self._prepare_for_removal(old)
        group.removeTab(idx)
        old.deleteLater()

        new_tab = SpreadsheetTab(
            node_id,
            vfs,
            self._host,
            group,
            initial_sheet_name=sheet_name if pinned else None,
            preferred_sheet=None if pinned else sheet_name,
        )
        watch_spreadsheet_tab(new_tab, self._host, self.tab_groups)
        if tab_key is not None:
            new_tab.setProperty(TAB_KEY_PROPERTY, tab_key)
        if is_workbook_extension(file_fmt):
            new_label = f"{Path(file_name).name} — {sheet_name}"
        else:
            new_label = Path(file_name).name
        group.insertTab(idx, new_tab, new_label)
        group.setCurrentIndex(idx)
        self._groups.set_focused(group)

    def open_workspace_filter_tab(self, query: str) -> None:
        """单例 Tab：列出工作空间内名称匹配的文件与文件夹。"""
        self._opener.open_workspace_filter_tab(query)

    def focus_navigation_tab(self) -> None:
        """切换到导航面板 Tab（工作空间打开后始终存在）。"""
        self._opener.focus_navigation_tab()

    def open_task_center_tab(self, focus_task_id: str | None = None) -> None:
        """单例 Tab：批量生成 / 校验任务列表；可选选中 ``focus_task_id``。"""
        self._opener.open_task_center_tab(focus_task_id)

    # -- 关闭 --
    def close_tab_at(self, idx: int) -> bool:
        """关闭主栏第 ``idx`` 个 Tab；未保存时询问用户。

        Returns:
            ``False`` 表示用户取消，页签保持打开。
        """
        return self._close_tab_in(self._tabs, idx)

    def close_all_tabs(self) -> bool:
        """退出前逐个关闭 Tab（仍会尊重未保存更改的询问）。

        Returns:
            ``False`` 表示用户取消关闭，调用方不应继续关窗或切库。
        """
        for group in list(self.tab_groups()):
            for i in range(group.count() - 1, -1, -1):
                if not self._close_tab_in(group, i):
                    return False
        self._groups.collapse_secondary_if_empty()
        return True

    def confirm_discard_for_nodes(self, subtree_ids: frozenset[str]) -> bool:
        """删除或移入回收站之前，先询问这些节点上未保存的页签。

        Returns:
            ``False`` 表示用户取消，调用方不应继续删除。
        """
        dead = set(subtree_ids)
        for _group, _index, widget in self._groups.iter_widgets():
            if isinstance(widget, (NavigationPanelTab, GenerationTaskCenterTab)):
                continue
            if not self._is_closed_by_deletion(widget, dead):
                continue
            if not self._confirm_discard(widget):
                return False
        return True

    def close_tabs_for_deleted_nodes(self, subtree_ids: frozenset[str]) -> None:
        """关闭指向已删除节点（含子树）的内容区 Tab，避免保留失效视图。"""
        dead = set(subtree_ids)
        to_close: list[tuple[QTabWidget, int]] = []
        for group, index, widget in self._groups.iter_widgets():
            if isinstance(widget, (NavigationPanelTab, GenerationTaskCenterTab)):
                continue
            if not self._is_closed_by_deletion(widget, dead):
                continue
            to_close.append((group, index))
        logger.debug(
            "close_tabs_for_deleted_nodes: subtree_size={} closing_tabs={}",
            len(subtree_ids),
            len(to_close),
        )
        for group, index in reversed(to_close):
            ww = group.widget(index)
            group.removeTab(index)
            if ww is not None:
                node_id = node_id_for_tab_key(ww.property(TAB_KEY_PROPERTY))
                self._prepare_for_removal(ww)
                ww.deleteLater()
                if isinstance(ww, OvitalMapPreviewTab) and node_id:
                    drop_session(node_id)
        self._groups.collapse_secondary_if_empty()

    # -- 联动刷新 --
    def refresh_folder_listings(self) -> None:
        """VFS 增删改后刷新全部文件夹浏览 Tab（含筛选 Tab）的行列表。"""
        logger.debug("refresh_folder_listings: tab_count={}", sum(group.count() for group in self.tab_groups()))
        for _group, _index, w in self._groups.iter_widgets():
            if isinstance(w, FolderBrowseTab):
                w.refresh_listing()

    def notify_file_content_synced(self, node_id: str) -> None:
        """节点 ``extra`` 等影响图标的数据变更后，刷新已打开的文件夹浏览 Tab。"""
        for _group, _index, w in self._groups.iter_widgets():
            if isinstance(w, FolderBrowseTab):
                w.notify_file_content_synced(node_id)

    def refresh_tab_titles(self, node_id: str) -> None:
        """VFS 重命名后刷新该节点相关 Tab 的标题。"""
        if self._workspace.catalog is None:
            return
        name = self._node_label(node_id)
        for group, index, w in self._groups.iter_widgets():
            key = w.property(TAB_KEY_PROPERTY)
            if key in (preview_tab_key(node_id), folder_tab_key(node_id)):
                group.setTabText(index, name)
                continue
            if key == export_tab_key(node_id):
                group.setTabText(index, f"{name} · 出图")
                continue
            if isinstance(w, TextEditorTab) and w.node_id == node_id:
                group.setTabText(index, name)
                continue
            if w.property("fx_workbook_node_id") == node_id:
                sheet = w.property("fx_sheet_name")
                if isinstance(sheet, str):
                    group.setTabText(index, f"{name} — {sheet}")

    def refresh_spreadsheet_tabs(self, refresh: Callable[[SpreadsheetTab], None]) -> None:
        """对所有表格预览 Tab 执行一次刷新（有效期底色、变量求解按钮等全局设置）。"""
        for _group, _index, w in self._groups.iter_widgets():
            if isinstance(w, SpreadsheetTab):
                refresh(w)

    def apply_navigation_panel_titles(self, title: str, subtitle: str) -> None:
        """系统名称配置变更后刷新导航面板主副标题。"""
        for _group, _index, w in self._groups.iter_widgets():
            if isinstance(w, NavigationPanelTab):
                w.set_system_title(title)
                w.set_navigation_subtitle(subtitle)

    def rebuild_navigation_panel_actions(self) -> None:
        """导航面板设置保存后重建快捷卡片。"""
        for _group, _index, w in self._groups.iter_widgets():
            if isinstance(w, NavigationPanelTab):
                w.rebuild_actions()

    # -- 内部 --
    def _node_label(self, node_id: str) -> str:
        node = self._workspace.require_vfs().get(node_id)
        return node.name if node is not None else node_id

    def _is_closed_by_deletion(self, w: QWidget, dead: set[str]) -> bool:
        if node_id_for_tab_key(w.property(TAB_KEY_PROPERTY)) in dead:
            return True
        if isinstance(w, (TextEditorTab, SpreadsheetTab)):
            return w.node_id in dead
        return False

    def _confirm_discard(self, w: QWidget) -> bool:
        """未保存内容时询问用户；返回 ``False`` 表示用户取消关闭。"""
        if isinstance(w, SpreadsheetTab):
            if not w.is_dirty:
                return True
            return self._ask_save_dirty("表格有未保存更改，是否保存？", w.save)
        if isinstance(w, TextEditorTab):
            if not w.is_dirty:
                return True
            return self._ask_save_dirty("是否保存更改？", w.save)
        if isinstance(w, OvitalMapPreviewTab):
            if not w.is_dirty:
                return True
            return self._ask_save_dirty("地图标注有未保存更改，是否保存？", w.save)
        if isinstance(w, DwgPreviewTab):
            return w.request_close()
        return True

    def _ask_save_dirty(self, message: str, save: Callable[[], object]) -> bool:
        answer = QMessageBox.question(
            self._window,
            "未保存",
            message,
            QMessageBox.StandardButton.Save
            | QMessageBox.StandardButton.Discard
            | QMessageBox.StandardButton.Cancel,
        )
        if answer == QMessageBox.StandardButton.Cancel:
            return False
        if answer == QMessageBox.StandardButton.Save:
            saved = save()
            if saved is False:
                return False
        return True

    def _close_export_tab(self, node_id: str) -> None:
        """关掉地图页时一并关掉它的出图页。"""
        key = export_tab_key(node_id)
        for group in self.tab_groups():
            for i in range(group.count() - 1, -1, -1):
                widget = group.widget(i)
                if widget is None or widget.property(TAB_KEY_PROPERTY) != key:
                    continue
                group.removeTab(i)
                self._prepare_for_removal(widget)
                widget.deleteLater()
        self._groups.collapse_secondary_if_empty()

    def _prepare_for_removal(self, ww: QWidget) -> None:
        """在 ``removeTab`` + ``deleteLater`` 之前释放 Tab 持有的后台资源（工作线程、临时文件登记）。"""
        if not isinstance(ww, PreparableTab):
            return
        try:
            ww.prepare_destroy()
        except Exception:  # noqa: BLE001
            logger.exception("关闭 Tab 时 prepare_destroy 失败")

    def _on_group_close_requested(self, group: object, idx: int) -> None:
        if isinstance(group, QTabWidget):
            self._close_tab_in(group, idx)

    def _on_tab_move_requested(self, key: str, target: object) -> None:
        if not isinstance(target, QTabWidget):
            return
        widget = self._find_widget_by_key(key)
        if widget is None or isinstance(widget, NavigationPanelTab):
            return
        source = self._groups.find_group(widget)
        if source is None or source is target:
            return
        self._move_widget(widget, source, target)

    def _on_split_requested(self, orientation: object) -> None:
        if orientation in (Qt.Orientation.Horizontal, Qt.Orientation.Vertical):
            self._split_editor(orientation)

    def _on_move_to_other_requested(self, widget: object) -> None:
        if isinstance(widget, QWidget):
            self.move_tab_to_other_pane(widget)

    def _close_tab_in(self, group: QTabWidget, idx: int) -> bool:
        w = group.widget(idx)
        if w is None or isinstance(w, NavigationPanelTab):
            return True
        if not self._confirm_discard(w):
            return False
        map_node_id = None
        if isinstance(w, OvitalMapPreviewTab):
            map_node_id = node_id_for_tab_key(w.property(TAB_KEY_PROPERTY))
        group.removeTab(idx)
        self._prepare_for_removal(w)
        w.deleteLater()
        if map_node_id:
            self._close_export_tab(map_node_id)
            drop_session(map_node_id)
        self._groups.collapse_secondary_if_empty()
        return True

    def _find_widget_by_key(self, key: str) -> QWidget | None:
        for _group, _index, widget in self._groups.iter_widgets():
            if widget.property(TAB_KEY_PROPERTY) == key:
                return widget
        return None

    def _find_widget_by_node(self, node_id: str) -> QWidget | None:
        keys = {preview_tab_key(node_id), folder_tab_key(node_id)}
        for _group, _index, widget in self._groups.iter_widgets():
            if widget.property(TAB_KEY_PROPERTY) in keys:
                return widget
        return None

    def _focus_widget(self, widget: QWidget) -> None:
        group = self._groups.find_group(widget)
        if group is None:
            return
        group.setCurrentWidget(widget)
        self._groups.set_focused(group)

    def _move_widget(self, widget: QWidget, source: QTabWidget, target: QTabWidget) -> None:
        index = source.indexOf(widget)
        if index < 0:
            return
        title = source.tabText(index)
        source.removeTab(index)
        target.addTab(widget, title)
        target.setCurrentWidget(widget)
        self._groups.set_focused(target)
        self._groups.collapse_secondary_if_empty()

    def save_split_state(self) -> dict[str, object]:
        return self._groups.save_state()

    def restore_split_state(self, orientation: int, sizes: list[int], split: bool) -> None:
        self._groups.restore_state(orientation, sizes, split)


__all__ = [
    "DocumentAreaController",
    "DocumentAreaDeps",
    "PreparableTab",
]
