"""内容区 Tab 的打开与聚焦：文件夹浏览页、特殊预览页与固定功能页。

只负责「该开哪个 Tab、已有同键 Tab 时如何聚焦」，关闭与刷新仍由
:class:`~fx.ui.document_area.DocumentAreaController` 负责。
"""

from __future__ import annotations

from typing import TYPE_CHECKING

from fx.domain.reference_directory import spec_from_extra
from fx.core.vfs.directory_visibility import get_directory_visibility_policy
from fx.core.vfs.service import ROOT_NODE_ID
from fx.ui.reference_table_watch import watch_spreadsheet_tab
from fx.ui.document_area_deps import DocumentAreaDeps
from fx.ui.document_area_keys import (
    TAB_KEY_PROPERTY,
    TAB_KEY_NAVIGATION,
    TAB_KEY_TASK_CENTER,
    TAB_KEY_WORKSPACE_FILTER,
    folder_tab_key,
    preview_tab_key,
)
from fx.ui.tabs import (
    FolderBrowseTab,
    GenerationTaskCenterTab,
    SpecialTabProvider,
    SpreadsheetTab,
    TabOpenContext,
    WorkspaceFilterTab,
)
from fx.ui.welcome_tab import NavigationPanelTab

if TYPE_CHECKING:
    from fx.ui.document_area import DocumentAreaController

__all__ = ["DocumentTabOpener"]


class DocumentTabOpener:
    """按节点类型创建或聚焦内容区 Tab。"""

    def __init__(self, deps: DocumentAreaDeps, area: DocumentAreaController) -> None:
        self._deps = deps
        self._host = deps.host
        self._workspace = deps.workspace
        self._status_bar = deps.status_bar
        self._area = area

    @property
    def _tabs(self):
        """新页默认开在当前焦点栏。"""
        return self._area._groups.focused

    def open_node(self, node_id: str) -> None:
        """
        树或文件夹表触发：文件夹打开浏览 Tab，文件先查特殊预览注册，否则用系统默认程序打开。
        """
        if self._workspace.catalog is None:
            return
        vfs = self._workspace.require_vfs()
        node = vfs.get(node_id)
        if node is None:
            return
        if node.is_folder:
            self.open_folder_tab(node_id)
            return
        ctx = TabOpenContext(node_id=node_id, node=node, vfs=vfs, host=self._host)
        prov = self._deps.special_tabs.resolve(ctx)
        if prov is not None:
            self.open_special_tab(ctx, prov)
            return
        self._host.open_node_with_system_default(node_id)

    def open_folder_tab(self, folder_id: str, *, projection_anchor: str | None = None) -> None:
        """打开或聚焦某文件夹的浏览 Tab。引用目录会带上只读投影。"""
        if self._workspace.catalog is None:
            return
        vfs = self._workspace.require_vfs()
        if projection_anchor is None:
            node = vfs.get(folder_id)
            if node is not None and spec_from_extra(node.extra) is not None:
                projection_anchor = folder_id
        key = folder_tab_key(projection_anchor or folder_id, projection_anchor=projection_anchor)
        found = self._find_tab(key)
        if found is not None:
            group, idx, w = found
            group.setCurrentIndex(idx)
            self._area._groups.set_focused(group)
            if isinstance(w, FolderBrowseTab):
                if projection_anchor:
                    w.reveal(folder_id)
                else:
                    w.refresh_listing()
            return
        target = self._tabs
        tab = FolderBrowseTab(
            folder_id,
            vfs,
            self._deps.file_icons,
            self._host,
            target,
            action_registry=self._deps.action_registry,
            directory_visibility=get_directory_visibility_policy(),
            projection_anchor=projection_anchor,
        )
        tab.setProperty(TAB_KEY_PROPERTY, tab.tab_key())
        tab.navigated.connect(
            lambda fid, title, t=tab: self._on_folder_tab_navigated(t, fid, title)
        )
        title = self._folder_tab_title(folder_id, projection=projection_anchor is not None)
        target.addTab(tab, title)
        target.setCurrentWidget(tab)
        kind = "引用目录" if projection_anchor else "文件夹"
        self._status_bar.show_info(f"已打开{kind}: {title}", 2500)

    def open_special_tab(self, ctx: TabOpenContext, prov: SpecialTabProvider) -> None:
        """打开或聚焦由 :class:`~fx.ui.tabs.SpecialTabProvider` 提供的预览 Tab。"""
        key = preview_tab_key(ctx.node_id)
        found = self._find_tab(key)
        if found is not None:
            group, idx, _w = found
            group.setCurrentIndex(idx)
            self._area._groups.set_focused(group)
            return
        target = self._tabs
        widget = prov.create_tab(ctx)
        if isinstance(widget, SpreadsheetTab):
            watch_spreadsheet_tab(widget, self._host, self._area.tab_groups())
        widget.setProperty(TAB_KEY_PROPERTY, key)
        label = ctx.node.name
        target.addTab(widget, label)
        target.setCurrentWidget(widget)
        self._status_bar.show_info(f"已打开: {label}", 2000)

    def open_excel_sheet_tab(self, workbook_id: str, sheet_name: str) -> None:
        """
        树中虚拟 sheet 行：打开工作簿并定位到指定工作表。

        已存在同一文件的预览 Tab 时，用**新 Tab 实例**切换工作表（保留 ``fx_tab_key``），
        避免在同一个 ``QTableView`` 上残留列宽记忆。
        """
        if self._workspace.catalog is None:
            return
        vfs = self._workspace.require_vfs()
        key = preview_tab_key(workbook_id)
        for group, i, w in self._area._groups.iter_widgets():
            if isinstance(w, SpreadsheetTab) and w.property(TAB_KEY_PROPERTY) == key:
                if w.node_id == workbook_id and w.focus_sheet(sheet_name):
                    group.setCurrentIndex(i)
                    self._area._groups.set_focused(group)
                    base = self._node_label(workbook_id)
                    self._status_bar.show_info(f"已切换工作表: {base} — {sheet_name}", 2000)
                    return
                group.setCurrentIndex(i)
                self._area._groups.set_focused(group)
                return
        target = self._tabs
        tab = SpreadsheetTab(
            workbook_id,
            vfs,
            self._host,
            target,
            initial_sheet_name=sheet_name,
        )
        tab.setProperty(TAB_KEY_PROPERTY, key)
        watch_spreadsheet_tab(tab, self._host, self._area.tab_groups())
        base = self._node_label(workbook_id)
        target.addTab(tab, base)
        target.setCurrentWidget(tab)
        self._status_bar.show_info(f"已打开: {base} — {sheet_name}", 2000)

    def open_workspace_filter_tab(self, query: str) -> None:
        """单例 Tab：列出工作空间内名称匹配的文件与文件夹。"""
        if self._workspace.catalog is None:
            self._status_bar.show_info("请先打开工作空间", 2500)
            return
        found = self._find_tab(TAB_KEY_WORKSPACE_FILTER)
        if found is not None:
            group, idx, w = found
            if isinstance(w, WorkspaceFilterTab):
                w.set_search_query(query)
                w.refresh_listing()
                group.setCurrentIndex(idx)
                self._area._groups.set_focused(group)
                self._status_bar.show_info(f"筛选: {query}", 2000)
                return
        target = self._tabs
        tab = WorkspaceFilterTab(
            self._workspace.require_vfs(),
            self._deps.file_icons,
            self._host,
            target,
            action_registry=self._deps.action_registry,
            directory_visibility=get_directory_visibility_policy(),
        )
        tab.setProperty(TAB_KEY_PROPERTY, TAB_KEY_WORKSPACE_FILTER)
        tab.set_search_query(query)
        target.addTab(tab, "筛选")
        target.setCurrentWidget(tab)
        self._status_bar.show_info(f"已打开筛选 Tab: {query}", 2500)

    def focus_navigation_tab(self) -> None:
        """切换到导航面板 Tab（工作空间打开后始终存在）。"""
        found = self._find_tab(TAB_KEY_NAVIGATION)
        if found is None:
            for group, i, w in self._area._groups.iter_widgets():
                if isinstance(w, NavigationPanelTab):
                    found = (group, i, w)
                    break
        if found is not None:
            group, idx, _w = found
            group.setCurrentIndex(idx)
            self._area._groups.set_focused(group)

    def open_task_center_tab(self, focus_task_id: str | None = None) -> None:
        """单例 Tab：批量生成 / 校验任务列表；可选选中 ``focus_task_id``。"""
        found = self._find_tab(TAB_KEY_TASK_CENTER)
        if found is not None:
            group, idx, w = found
            group.setCurrentIndex(idx)
            self._area._groups.set_focused(group)
            if focus_task_id is not None and isinstance(w, GenerationTaskCenterTab):
                w.focus_task_by_id(focus_task_id)
            return
        target = self._tabs
        tab = GenerationTaskCenterTab(self._deps.task_center, self._host)
        tab.setProperty(TAB_KEY_PROPERTY, TAB_KEY_TASK_CENTER)
        added = target.addTab(tab, "任务中心")
        target.setCurrentIndex(added)
        if focus_task_id is not None:
            tab.focus_task_by_id(focus_task_id)

    def _find_tab(self, key: str):
        for group, index, widget in self._area._groups.iter_widgets():
            if widget.property(TAB_KEY_PROPERTY) == key:
                return group, index, widget
        return None

    def _node_label(self, node_id: str) -> str:
        node = self._workspace.require_vfs().get(node_id)
        return node.name if node is not None else node_id

    def _folder_tab_title(self, folder_id: str, *, projection: bool = False) -> str:
        if folder_id == ROOT_NODE_ID and not projection:
            return "工作空间"
        title = self._node_label(folder_id)
        if projection:
            return f"引用 · {title}"
        return title

    def _on_folder_tab_navigated(self, tab: FolderBrowseTab, folder_id: str, title: str) -> None:
        _ = folder_id
        tab.setProperty(TAB_KEY_PROPERTY, tab.tab_key())
        found = None
        for group, index, widget in self._area._groups.iter_widgets():
            if widget is tab:
                found = (group, index)
                break
        if found is not None:
            found[0].setTabText(found[1], title)
