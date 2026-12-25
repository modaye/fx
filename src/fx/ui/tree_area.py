"""左侧目录树区域：装配视图与交互协作者，并把 VFS 变更转成模型增量通知。

视图样式在 :mod:`fx.ui.tree_area_view`，单击防抖打开在 :mod:`fx.ui.tree_click_open`，
右键菜单在 :mod:`fx.ui.tree_context_menu`；模型本身（:mod:`fx.ui.tree_model`）只负责
索引与行缓存，拖放协议在 :mod:`fx.ui.tree_drag_drop`。
"""

from __future__ import annotations

from collections.abc import Iterable
from dataclasses import dataclass

from loguru import logger
from PySide6.QtCore import QItemSelectionModel, QModelIndex, QTimer, Qt
from PySide6.QtWidgets import QAbstractItemView, QWidget

from fx.domain.dtos import NodeDTO
from fx.core.vfs.directory_visibility import get_directory_visibility_policy
from fx.core.document.excel.metadata import is_workbook_filename
from fx.core.vfs.service import ROOT_NODE_ID, VirtualFsService
from fx.core.events.workspace_types import (
    NodeContentChanged,
    NodeMetaChanged,
    NodeStructureChanged,
    Origin,
    Topic,
)
from fx.core.workspace.session import WorkspaceSession
from fx.ui.action_registry import ActionRegistry
from fx.ui.components.status_bar import AppStatusBar
from fx.ui.document_area import DocumentAreaController
from fx.ui.file_icon_registry import FileIconRegistry
from fx.presentation.ports.host import HostShell
from fx.ui.tree_area_view import build_tree_area_view
from fx.ui.tree_click_open import TreeClickOpener
from fx.ui.tree_context_menu import TreeContextMenuController
from fx.ui.tree_model import VfsTreeModel
from fx.ui.vfs_drop_tree_view import VfsDropTreeView

__all__ = ["TreeAreaController", "TreeAreaDeps"]

_IMPORT_SUBTREE_INCREMENTAL_MAX = 800
"""导入目录的子树节点数超过该阈值时改为整树重建，避免逐行 ``beginInsertRows`` 卡住主线程。"""


@dataclass(frozen=True, slots=True)
class TreeAreaDeps:
    """树区域控制器需要的装配依赖。"""

    host: HostShell
    workspace: WorkspaceSession
    status_bar: AppStatusBar
    file_icons: FileIconRegistry
    action_registry: ActionRegistry
    document_area: DocumentAreaController


class TreeAreaController:
    """持有左侧 ``VfsDropTreeView`` 与其模型，并处理全部树交互与增量更新。"""

    def __init__(self, deps: TreeAreaDeps, parent: QWidget) -> None:
        self._host = deps.host
        self._workspace = deps.workspace
        self._status_bar = deps.status_bar
        self._file_icons = deps.file_icons
        self._docs = deps.document_area
        self._model: VfsTreeModel | None = None
        self._content_subscription = None
        self._meta_subscription = None

        view = build_tree_area_view(deps.host, parent)
        self._view = view
        self._menus = TreeContextMenuController(
            host=deps.host,
            view=view,
            action_registry=deps.action_registry,
            workspace=deps.workspace,
        )

        view.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
        view.customContextMenuRequested.connect(self._menus.show_for_index)
        hdr = view.header()
        hdr.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
        hdr.customContextMenuRequested.connect(self._menus.show_for_header)

        self._click_open = TreeClickOpener(view, self)

    @property
    def view(self) -> VfsDropTreeView:
        """树控件：由主窗口放入左右分栏。"""
        return self._view

    @property
    def model(self) -> VfsTreeModel | None:
        """树模型；未绑定工作区时为 None。"""
        return self._model

    # -- 工作区绑定 --

    def bind_workspace(self, vfs: VirtualFsService) -> None:
        """首次打开工作区时建模型，切换工作区时就地换 VFS 与可见性策略。"""
        visibility = get_directory_visibility_policy()
        if self._model is None:
            self._model = VfsTreeModel(
                vfs,
                self._file_icons,
                self._host.widget(),
                directory_visibility=visibility,
            )
            self._view.setModel(self._model)
            self._menus.bind_model(self._model)
            self._subscribe_workspace_events()
            return
        self._model.set_vfs(vfs)
        self._model.set_directory_visibility(visibility)

    def _subscribe_workspace_events(self) -> None:
        """
        订阅工作区变更，替代各页签手工调用 ``notify_*``。

        只处理影响目录树的两类：文件内容变了要清 sheet 懒加载缓存，
        元数据变了要重画图标。结构变化仍走 ``on_node_*`` 增量插入，
        因为树需要精确的行号，订阅层拿不到。
        """
        events = getattr(self._host, "workspace_events", None)
        if events is None or self._model is None:
            return
        self._content_subscription = events.subscribe(
            owner=self._view,
            slot=self._on_workspace_content_changed,
            topics={Topic.CONTENT},
            coalesce_ms=120,
        )
        self._meta_subscription = events.subscribe(
            owner=self._view,
            slot=self._on_workspace_meta_changed,
            topics={Topic.META},
            coalesce_ms=120,
        )

    def _on_workspace_content_changed(self, event: object) -> None:
        """文件字节变了：工作簿要清 sheet 子行缓存，其它类型重画该行即可。"""
        if self._model is None or not isinstance(event, NodeContentChanged):
            return
        self._model.notify_file_content_synced(event.node_id)

    def _on_workspace_meta_changed(self, event: object) -> None:
        """元数据变了：重画该行图标与显示文本。"""
        if self._model is None or not isinstance(event, NodeMetaChanged):
            return
        self._model.notify_file_content_synced(event.node_id)

    def set_header_caption(self, caption: str) -> None:
        """表头显示当前工作空间名。"""
        if self._model is not None:
            self._model.set_workspace_header_caption(caption)

    # -- 选中与拖放落点 --

    def selected_rows(self) -> list[QModelIndex]:
        selection = self._view.selectionModel()
        if selection is None:
            return []
        return list(selection.selectedRows())

    def folder_id_for_external_drop(self, index: QModelIndex) -> str:
        """供 :class:`~fx.ui.vfs_drop_tree_view.VfsDropTreeView` 解析系统拖入时的目标文件夹 id。"""
        if self._model is None:
            return ROOT_NODE_ID
        return self._model.folder_id_for_external_file_drop(index)

    # -- 增量更新（VFS 变更后的模型通知） --

    def refresh(self) -> None:
        """显式全量重建树（F5 / 菜单「刷新树」）；日常增删改用 ``on_node_*``。"""
        if self._model is None:
            return
        self._status_bar.show_info("正在刷新树…", 2500)
        m = self._model
        QTimer.singleShot(0, m.invalidate_and_reset)

    def notify_file_decoration_refresh(self, node_id: str) -> None:
        """节点 ``extra`` 等影响图标的数据变更后，刷新目录树与已打开的文件夹浏览 Tab。"""
        if self._model is not None:
            self._model.notify_file_content_synced(node_id)
        self._docs.notify_file_content_synced(node_id)

    def on_node_created(self, parent_id: str, child_id: str) -> None:
        """VFS 已新建子节点后的增量更新。"""
        if self._model is not None:
            self._model.notify_node_inserted(parent_id, child_id)
        self._docs.refresh_folder_listings()

    def on_import_finished(self, parent_id: str, result: NodeDTO | None) -> None:
        """导入本地文件/目录完成后更新树（单个文件因「跳过」策略未写入时 ``result`` 为 ``None``）。"""
        if self._model is None or result is None:
            return
        if result.is_folder:
            catalog = self._workspace.catalog
            if catalog is not None:
                n_sub = len(catalog.vfs().subtree_node_ids(result.id))
            else:
                n_sub = _IMPORT_SUBTREE_INCREMENTAL_MAX + 1
            if n_sub <= _IMPORT_SUBTREE_INCREMENTAL_MAX:
                self._model.notify_subtree_inserted_bfs(parent_id, result.id)
            else:
                self._status_bar.show_info(f"已导入较大目录（{n_sub} 个节点），正在刷新树…", 4000)
                self._model.invalidate_and_reset()
        else:
            self._model.notify_node_inserted(parent_id, result.id)
        self._docs.refresh_folder_listings()

    def apply_batch_created_nodes(self, node_ids: list[str]) -> None:
        """
        批量生成等场景下：按 VFS 中各新文件的 ``parent_id`` 增量插入树，避免整树重建。

        批量写入是在工作线程用另一个 catalog 完成的，主工作区的代次没有推进过，
        因此这里统一补发一次结构事件和每个文件的内容事件，让已打开的页签知道内容变了。
        """
        if self._workspace.catalog is None or self._model is None or not node_ids:
            return
        vfs = self._workspace.require_vfs()
        parent_ids: set[str] = set()
        inserted: list[str] = []
        for nid in node_ids:
            node = vfs.get(nid)
            if node is None:
                continue
            parent_id = node.parent_id or ROOT_NODE_ID
            parent_ids.add(parent_id)
            inserted.append(nid)
            self._model.notify_node_inserted(parent_id, nid)
        self._docs.refresh_folder_listings()
        events = self._host.workspace_events
        versions = self._workspace.versions
        for nid in inserted:
            events.publish_content(nid, versions.bump(nid) if versions is not None else 1, Origin.BATCH_GENERATE)
        if parent_ids:
            events.publish(
                NodeStructureChanged(frozenset(parent_ids), frozenset(inserted), "created", Origin.BATCH_GENERATE)
            )

    def resync_folders(self, folder_ids: Iterable[str]) -> None:
        """
        将若干父节点下的子行列表与 VFS 对齐（不整树 reset）。

        用于回收站移动等拿不到精确行号的路径，或右键「刷新」当前文件夹。
        """
        if self._model is None:
            return
        for fid in dict.fromkeys(folder_ids):
            self._model.notify_folder_children_resync(fid)
        self._docs.refresh_folder_listings()

    def on_node_deleted(
        self, parent_id: str, child_id: str, row: int, subtree_ids: frozenset[str]
    ) -> None:
        """VFS 已删除子树后的增量更新（须在删除**前**计算 row 与 subtree_ids）。"""
        logger.debug(
            "on_node_deleted: parent_id={} child_id={} row={} subtree_ids={}",
            parent_id,
            child_id,
            row,
            len(subtree_ids),
        )
        # 删除过程中禁止再使用旧索引做延迟单击打开，避免已删行与持久索引交错。
        self._click_open.cancel_pending()
        # 删除行前先释放当前选择，避免 QTreeView 在 removeRows 过程中继续绘制已删除索引。
        sm = self._view.selectionModel()
        if sm is not None:
            sm.clear()
        self._view.setCurrentIndex(QModelIndex())
        if self._model is not None:
            self._model.notify_node_removed(parent_id, child_id, row, subtree_ids)
        logger.debug("on_node_deleted: model update finished child_id={}", child_id)
        self._docs.close_tabs_for_deleted_nodes(subtree_ids)
        logger.debug("on_node_deleted: closed related tabs child_id={}", child_id)
        QTimer.singleShot(0, self._docs.refresh_folder_listings)

    def on_node_moved(
        self,
        old_parent_id: str,
        new_parent_id: str,
        child_id: str,
        old_row: int,
        new_row: int,
        snapshot_old_parent_kids: list[str],
        snapshot_new_parent_kids_before: list[str],
    ) -> None:
        """VFS 已完成跨目录移动后的增量更新（与拖放使用相同模型通知路径）。"""
        if self._model is not None:
            self._model.notify_node_moved_cross_parent(
                old_parent_id,
                new_parent_id,
                child_id,
                old_row,
                new_row,
                snapshot_old_parent_kids,
                snapshot_new_parent_kids_before,
            )
        self._docs.refresh_folder_listings()

    def on_node_renamed(self, node_id: str) -> None:
        """VFS 重命名后刷新树项与已打开 Tab 标题。"""
        if self._model is not None:
            self._model.notify_node_renamed(node_id)
        self._docs.refresh_tab_titles(node_id)
        self._docs.refresh_folder_listings()

    def notify_workbook_saved(self, node_id: str) -> None:
        """保存文件后若节点为 Excel 工作簿，刷新树中虚拟 sheet 列表缓存。

        目前没有调用方：工作簿字节变化已由 :attr:`workspace_events` 统一发布，
        树在订阅 ``CONTENT`` 后自行刷新。保留此方法仅为兼容旧接线。
        """
        if self._model is None or self._workspace.catalog is None:
            return
        node = self._workspace.require_vfs().get(node_id)
        if node is not None and is_workbook_filename(node.name):
            self._model.notify_workbook_bytes_changed(node_id)

    # -- 展开 / 折叠 / 定位 --

    def is_node_expanded(self, node_id: str) -> bool:
        """当前树中某节点是否处于展开状态。"""
        if self._model is None:
            return False
        if node_id == ROOT_NODE_ID:
            return self._has_expanded_items()
        idx = self._model.index_for_node_id(node_id)
        return idx.isValid() and self._view.isExpanded(idx)

    def expand_recursively(self, node_id: str) -> None:
        """展开某文件夹及其子层级。"""
        if self._model is None:
            return
        if node_id == ROOT_NODE_ID:
            self._view.expandAll()
            return
        idx = self._model.index_for_node_id(node_id)
        if idx.isValid():
            self._view.expandRecursively(idx)

    def collapse_recursively(self, node_id: str) -> None:
        """折叠某文件夹及其子层级。"""
        if self._model is None:
            return
        if node_id == ROOT_NODE_ID:
            self._view.collapseAll()
            return
        idx = self._model.index_for_node_id(node_id)
        if not idx.isValid():
            return
        self._collapse(idx)

    def reveal(self, node_id: str, *, open_node: bool = True) -> None:
        """
        在左侧树中展开祖先文件夹、选中并滚动到 ``node_id``；可选再打开该节点（预览/浏览 Tab）。

        供任务中心等从虚拟路径定位到树节点。
        """
        if self._model is None:
            if open_node:
                self.open_node(node_id)
            return
        idx = self._model.index_for_node_id(node_id)
        if not idx.isValid():
            if open_node:
                self.open_node(node_id)
            return
        parent = idx.parent()
        while parent.isValid():
            self._view.expand(parent)
            parent = parent.parent()
        self._view.setCurrentIndex(idx)
        self._view.scrollTo(idx, QAbstractItemView.ScrollHint.PositionAtCenter)
        sm = self._view.selectionModel()
        if sm is not None:
            sm.select(
                idx,
                QItemSelectionModel.SelectionFlag.ClearAndSelect
                | QItemSelectionModel.SelectionFlag.Rows,
            )
        if open_node:
            self.open_node(node_id)

    def open_node(self, node_id: str) -> None:
        """
        树或文件夹表触发：文件夹打开浏览 Tab；文件先查特殊预览注册，否则系统默认打开。
        """
        if self._model is None:
            return
        self._docs.open_node(node_id)

    # -- 单击防抖打开的宿主接口 --

    def tree_model(self) -> VfsTreeModel | None:
        return self._model

    def open_excel_sheet(self, workbook_id: str, sheet_name: str) -> None:
        self._docs.open_excel_sheet_tab(workbook_id, sheet_name)

    def open_reference_link(self, anchor_id: str, target_id: str) -> None:
        """引用投影里的文件夹继续只读展开；文件则打开原节点。"""
        if self._workspace.catalog is None:
            return
        node = self._workspace.require_vfs().get(target_id)
        if node is None:
            return
        if node.is_folder:
            self._docs.open_projection_folder(anchor_id, target_id)
            return
        self.open_node(target_id)

    def _collapse(self, index: QModelIndex) -> None:
        model = self._model
        if model is None:
            return

        def collapse_children(parent: QModelIndex) -> None:
            for r in range(model.rowCount(parent)):
                child = model.index(r, 0, parent)
                if child.isValid():
                    collapse_children(child)
            self._view.collapse(parent)

        collapse_children(index)

    def _has_expanded_items(self) -> bool:
        """根上下文菜单使用：整棵树中是否存在至少一个已展开的有效节点。"""
        model = self._model
        if model is None:
            return False

        def walk(parent: QModelIndex) -> bool:
            for row in range(model.rowCount(parent)):
                idx = model.index(row, 0, parent)
                if not idx.isValid():
                    continue
                if self._view.isExpanded(idx):
                    return True
                if walk(idx):
                    return True
            return False

        return walk(QModelIndex())
