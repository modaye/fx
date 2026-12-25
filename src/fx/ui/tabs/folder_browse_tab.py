"""虚拟目录表格浏览 Tab：列出子节点、面包屑与上一级，与子项打开联动。"""

from __future__ import annotations

from PySide6.QtCore import QModelIndex, Qt, Signal
from PySide6.QtWidgets import (
    QApplication,
    QFrame,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QLineEdit,
    QMenu,
    QPushButton,
    QSizePolicy,
    QTableView,
    QVBoxLayout,
    QWidget,
)

from fx.domain.dtos import NodeDTO
from fx.domain.reference_directory import spec_from_extra
from fx.core.vfs.directory_visibility import DirectoryVisibilityPolicy
from fx.core.vfs.service import ROOT_NODE_ID, VirtualFsService
from fx.ui.action_registry import ActionContext, ActionRegistry
from fx.ui.document_area_keys import folder_tab_key
from fx.ui.file_icon_registry import FileIconRegistry
from fx.presentation.ports.host import HostShell
from fx.ui.reference_appearance import PROJECTION_BANNER_BG
from fx.ui.tabs.folder_browse_crumbs import FolderBreadcrumbs
from fx.ui.tabs.folder_browse_model import FolderTableModel
from fx.ui.tabs.folder_browse_nav import (
    folder_tab_title,
    path_segments,
    projection_path_segments,
    projection_up_id,
    visible_parent_id,
)


class FolderBrowseTab(QWidget):
    """
    展示某文件夹直接子项的表格视图；单击行由 ``host`` 打开子文件夹或文件。

    顶栏为单行：「上一级」、可横向滚动的路径面包屑（``›`` 分隔）、右侧固定宽度名称筛选框，
    布局与视觉参考 py-tplx ``FolderViewTab``，避免搜索框占满整行。
    表格支持点击列头排序；默认不启用列排序，子项顺序与目录树一致（``order_index``）。
    切换当前浏览的文件夹时会清空名称筛选与列排序，避免沿用上级的关键字导致子目录「似乎缺项」。

    ``navigated`` 在目录切换时发出，供主窗口更新 Tab 标题与 ``fx_tab_key``。

    当前使用独立的 ``FolderTableModel``（表格列与懒加载策略与 ``VfsTreeModel`` 不同）；
    与树视图的同步依赖 ``DocumentAreaController.refresh_folder_listings``；若要合并为同一模型需额外的
    QAbstractProxyModel/适配层，改动面大，暂不实施。
    """

    navigated = Signal(str, str)  # folder_id, tab_title

    def __init__(
        self,
        folder_node_id: str,
        vfs: VirtualFsService,
        icons: FileIconRegistry,
        host: HostShell,
        parent: QWidget | None = None,
        *,
        action_registry: ActionRegistry | None = None,
        directory_visibility: DirectoryVisibilityPolicy | None = None,
        projection_anchor: str | None = None,
    ) -> None:
        super().__init__(parent)
        self.setObjectName("FolderBrowseTab")
        self._vfs = vfs
        self._host = host
        self._action_registry = action_registry
        self._visibility = directory_visibility
        anchor = projection_anchor
        if anchor is None:
            node = vfs.get(folder_node_id)
            if node is not None and spec_from_extra(node.extra) is not None:
                anchor = folder_node_id
        self._projection_anchor = anchor
        self._model = FolderTableModel(
            vfs,
            folder_node_id,
            icons,
            directory_visibility=directory_visibility,
            projection_anchor=anchor,
        )
        self._setup_ui()
        self._emit_nav_title()

    def _setup_ui(self) -> None:
        layout = QVBoxLayout(self)
        layout.setContentsMargins(4, 4, 4, 4)
        layout.setSpacing(6)

        # 单行顶栏：上一级 + 可横向滚动的面包屑（左对齐）+ 右侧固定宽度搜索框（参考 py-tplx）
        top_bar = QFrame(self)
        top_bar.setObjectName("folderBrowseTopBar")
        top = QHBoxLayout(top_bar)
        top.setContentsMargins(8, 6, 8, 6)
        top.setSpacing(10)

        self._up_btn = QPushButton("上一级", top_bar)
        self._up_btn.setObjectName("folderBrowseUpBtn")
        self._up_btn.setSizePolicy(QSizePolicy.Policy.Fixed, QSizePolicy.Policy.Fixed)
        self._up_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self._up_btn.clicked.connect(self._go_up)
        top.addWidget(self._up_btn, alignment=Qt.AlignmentFlag.AlignVCenter)

        self._crumbs = FolderBreadcrumbs(top_bar)
        top.addWidget(self._crumbs.scroll, stretch=1)

        self._filter_edit = QLineEdit(top_bar)
        self._filter_edit.setObjectName("folderBrowseFilter")
        self._filter_edit.setPlaceholderText("筛选名称…")
        self._filter_edit.setClearButtonEnabled(True)
        self._filter_edit.setFixedWidth(240)
        self._filter_edit.setSizePolicy(QSizePolicy.Policy.Fixed, QSizePolicy.Policy.Fixed)
        self._filter_edit.setMaximumHeight(30)
        self._filter_edit.textChanged.connect(self._model.set_name_filter)
        top.addWidget(self._filter_edit, alignment=Qt.AlignmentFlag.AlignVCenter)

        layout.addWidget(top_bar)

        self._banner = QLabel(self)
        self._banner.setWordWrap(True)
        self._banner.setStyleSheet(
            f"QLabel {{ background: {PROJECTION_BANNER_BG}; color: #4A148C; "
            "border-radius: 4px; padding: 6px 8px; }"
        )
        self._banner.setText(
            "引用目录。名单按表格的一列匹配源文件夹，可以打开、检查和导出原文件；"
            "不能移动、改名或删除这些投影。表格内容变化后，名单会跟着变。"
        )
        self._banner.setVisible(self._projection_anchor is not None)
        layout.addWidget(self._banner)

        self._table = QTableView(self)
        self._table.setModel(self._model)
        self._table.setAlternatingRowColors(True)
        self._table.setSelectionBehavior(QTableView.SelectionBehavior.SelectRows)
        self._table.setSelectionMode(QTableView.SelectionMode.ExtendedSelection)
        self._table.verticalHeader().setVisible(False)
        self._table.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
        self._table.customContextMenuRequested.connect(self._on_table_context_menu)
        hdr = self._table.horizontalHeader()
        hdr.setSectionResizeMode(0, QHeaderView.ResizeMode.Stretch)
        for c in (1, 2, 3):
            hdr.setSectionResizeMode(c, QHeaderView.ResizeMode.ResizeToContents)
        hdr.setSectionsClickable(True)
        hdr.setSortIndicatorShown(True)
        self._table.setSortingEnabled(True)
        hdr.setSortIndicator(-1, Qt.SortOrder.AscendingOrder)
        self._table.clicked.connect(self._on_row_clicked)
        layout.addWidget(self._table)

        self._rebuild_breadcrumbs()

    def _on_table_context_menu(self, pos) -> None:
        if self._action_registry is None:
            return
        idx = self._table.indexAt(pos)
        indexes = list(self._table.selectionModel().selectedRows())
        nodes: list[NodeDTO] = []
        seen: set[str] = set()
        for ix in indexes:
            n = self._model.node_at_row(ix.row())
            if n is not None and n.id not in seen:
                nodes.append(n)
                seen.add(n.id)
        if not nodes and idx.isValid():
            n = self._model.node_at_row(idx.row())
            if n is not None:
                nodes.append(n)
        background = False
        if not nodes:
            cur = self._vfs.get(self._model.folder_id)
            if cur is not None:
                nodes = [cur]
                background = True
        m = QMenu(self)
        ctx = ActionContext(
            vfs=self._vfs,
            host=self._host,
            selected_nodes=nodes,
            structure_lock=self._structure_lock(nodes, background=background),
        )
        self._action_registry.populate_menu(m, ctx)
        m.exec(self._table.viewport().mapToGlobal(pos))

    @property
    def folder_id(self) -> str:
        """当前浏览的文件夹节点 id。"""
        return self._model.folder_id

    @property
    def projection_anchor(self) -> str | None:
        """非空表示这个页签走的是引用目录的只读投影。"""
        return self._projection_anchor

    def tab_key(self) -> str:
        """投影页签始终用引用目录做键，避免和真实文件夹的页签撞在一起。"""
        if self._projection_anchor:
            return folder_tab_key(self._projection_anchor, projection_anchor=self._projection_anchor)
        return folder_tab_key(self._model.folder_id)

    def reveal(self, folder_id: str) -> None:
        """在当前投影里打开另一个文件夹；普通页签则只刷新。"""
        if folder_id == self._model.folder_id:
            self.refresh_listing()
            return
        self._navigate_to(folder_id)

    def refresh_if_bound(self, table_node_id: str) -> None:
        """打开中的表格变了，并且这个页签绑的就是那张表时，重算名单。"""
        anchor_id = self._projection_anchor
        if not anchor_id:
            return
        anchor = self._vfs.get(anchor_id)
        spec = spec_from_extra(anchor.extra) if anchor is not None else None
        if spec is not None and spec.table_node_id == table_node_id:
            self.refresh_listing()

    def _structure_lock(self, nodes: list[NodeDTO], *, background: bool) -> str:
        if self._projection_anchor:
            if background and len(nodes) == 1 and nodes[0].id == self._projection_anchor:
                return "reference"
            return "projection"
        if len(nodes) == 1 and spec_from_extra(nodes[0].extra) is not None:
            return "reference"
        return ""

    def _emit_nav_title(self) -> None:
        fid = self._model.folder_id
        title = folder_tab_title(fid, self._vfs)
        if self._projection_anchor:
            title = f"引用 · {title}"
        self.navigated.emit(fid, title)

    def apply_directory_visibility(self, policy: DirectoryVisibilityPolicy | None) -> None:
        """配置变更后更新列表与面包屑，并在当前目录被隐藏时跳转到可见祖先。"""
        self._visibility = policy
        self._model.set_directory_visibility(policy)
        self._redirect_if_current_obscured()
        self.refresh_listing()

    def _redirect_if_current_obscured(self) -> None:
        if self._visibility is None or self._visibility.show_all:
            return
        fid = self._model.folder_id
        if not self._visibility.is_obscured(fid, self._vfs):
            return
        target = self._visibility.nearest_visible_ancestor_id(fid, self._vfs)
        if target != fid:
            self._model.set_folder_id(target, reset_name_filter=True)

    def _rebuild_breadcrumbs(self) -> None:
        fid = self._model.folder_id
        if self._projection_anchor:
            segments = projection_path_segments(self._projection_anchor, fid, self._vfs)
            self._up_btn.setEnabled(fid != self._projection_anchor)
        else:
            segments = path_segments(fid, self._vfs, self._visibility)
            self._up_btn.setEnabled(fid != ROOT_NODE_ID)
        self._crumbs.rebuild(segments, on_navigate=self._navigate_to)

    def _clear_table_sort_indicator(self) -> None:
        hdr = self._table.horizontalHeader()
        hdr.setSortIndicator(-1, Qt.SortOrder.AscendingOrder)

    def _navigate_to(self, folder_id: str) -> None:
        changed = folder_id != self._model.folder_id
        if changed:
            self._filter_edit.blockSignals(True)
            self._filter_edit.clear()
            self._filter_edit.blockSignals(False)
            self._clear_table_sort_indicator()
        self._model.set_folder_id(folder_id, reset_name_filter=changed)
        self._rebuild_crumbs_after_model_change()

    def _rebuild_crumbs_after_model_change(self) -> None:
        self._rebuild_breadcrumbs()
        self._emit_nav_title()

    def _go_up(self) -> None:
        if self._projection_anchor:
            pid = projection_up_id(self._projection_anchor, self._model.folder_id, self._vfs)
        else:
            pid = visible_parent_id(self._model.folder_id, self._vfs, self._visibility)
        if pid is None:
            return
        self._filter_edit.blockSignals(True)
        self._filter_edit.clear()
        self._filter_edit.blockSignals(False)
        self._clear_table_sort_indicator()
        self._model.set_folder_id(pid, reset_name_filter=True)
        self._rebuild_crumbs_after_model_change()

    def _on_row_clicked(self, index: QModelIndex) -> None:
        if not index.isValid():
            return
        mods = QApplication.keyboardModifiers()
        extended_select = bool(
            mods
            & (
                Qt.KeyboardModifier.ControlModifier
                | Qt.KeyboardModifier.ShiftModifier
                | Qt.KeyboardModifier.MetaModifier
            )
        )
        node = self._model.node_at_row(index.row())
        if node is None:
            return
        if node.is_folder:
            if extended_select:
                return
            self._filter_edit.blockSignals(True)
            self._filter_edit.clear()
            self._filter_edit.blockSignals(False)
            self._clear_table_sort_indicator()
            self._model.set_folder_id(node.id, reset_name_filter=True)
            self._rebuild_crumbs_after_model_change()
            return
        if extended_select:
            return
        self._host.open_tree_node(node.id)

    def notify_file_content_synced(self, node_id: str) -> None:
        """虚拟文件元数据/内容变更后刷新列表行图标等（与目录树 ``notify_file_content_synced`` 对齐）。"""
        self._model.notify_file_content_synced(node_id)

    def refresh_listing(self) -> None:
        """VFS 变更后刷新当前目录列表与面包屑文案。"""
        self._redirect_if_current_obscured()
        fid = self._model.folder_id
        self._model.set_folder_id(fid)
        self._rebuild_breadcrumbs()
