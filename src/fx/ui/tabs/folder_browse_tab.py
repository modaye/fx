"""虚拟目录表格浏览 Tab：列出子节点、面包屑与上一级，与子项打开联动。"""

from __future__ import annotations

from datetime import timezone
from typing import Any

from PySide6.QtCore import QAbstractTableModel, QModelIndex, Qt, Signal
from PySide6.QtWidgets import (
    QApplication,
    QFrame,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QLineEdit,
    QMenu,
    QPushButton,
    QScrollArea,
    QSizePolicy,
    QTableView,
    QVBoxLayout,
    QWidget,
)

from fx.domain.dtos import NodeDTO
from fx.services.directory_visibility import DirectoryVisibilityPolicy
from fx.services.virtual_fs import ROOT_NODE_ID, VirtualFsService
from fx.ui.action_registry import ActionContext, ActionRegistry
from fx.ui.file_icon_registry import FileIconRegistry


def _human_size(n: int | None) -> str:
    if n is None:
        return ""
    size = float(n)
    for unit in ("B", "KB", "MB", "GB"):
        if size < 1024:
            if unit == "B":
                return f"{int(size)} {unit}"
            return f"{size:.1f} {unit}"
        size /= 1024
    return f"{size:.1f} TB"


def _type_label(node: NodeDTO) -> str:
    if node.is_folder:
        return "文件夹"
    name = node.name.lower()
    mapping = {
        ".pdf": "PDF",
        ".docx": "Word 文档",
        ".xlsx": "Excel",
        ".txt": "文本",
        ".md": "Markdown",
        ".py": "Python",
        ".json": "JSON",
        ".csv": "CSV",
    }
    for ext, label in mapping.items():
        if name.endswith(ext):
            return label
    if "." in name:
        return f"{name[name.rindex('.') + 1 :].upper()} 文件"
    return "文件"


def _format_local_datetime(dt) -> str:  # noqa: ANN001
    """将数据库 UTC 时间显示为系统本地时间。"""
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt.astimezone().strftime("%Y-%m-%d %H:%M")


class _FolderTableModel(QAbstractTableModel):
    HEADERS = ["名称", "类型", "大小", "修改时间"]

    def __init__(
        self,
        vfs: VirtualFsService,
        folder_id: str,
        icons: FileIconRegistry,
        *,
        directory_visibility: DirectoryVisibilityPolicy | None = None,
    ) -> None:
        super().__init__()
        self._vfs = vfs
        self._icons = icons
        self._visibility = directory_visibility
        self._folder_id = folder_id
        self._filter_lower: str = ""
        self._sort_column: int | None = None
        self._sort_order = Qt.SortOrder.AscendingOrder
        self._all_rows: list[NodeDTO] = []
        self._rows: list[NodeDTO] = []
        self._reload()

    def set_folder_id(self, folder_id: str, *, reset_name_filter: bool = False) -> None:
        """
        切换当前列出的目录并重载子项。

        ``reset_name_filter``：为 True 时清空名称筛选（在浏览路径变化时应为 True，避免沿用
        上级目录的筛选子串）；仅 VFS 刷新且目录未变时应为 False。
        """
        folder_changed = folder_id != self._folder_id
        self.beginResetModel()
        self._folder_id = folder_id
        if reset_name_filter:
            self._filter_lower = ""
        if folder_changed:
            self._sort_column = None
            self._sort_order = Qt.SortOrder.AscendingOrder
        self._reload()
        self.endResetModel()

    def set_name_filter(self, text: str) -> None:
        """按名称子串过滤当前列表（不区分大小写）。"""
        self.beginResetModel()
        self._filter_lower = text.strip().lower()
        self._apply_filter()
        self.endResetModel()

    def clear_column_sort(self) -> None:
        """恢复为未按列排序（与目录树一致的 VFS 子项顺序）。"""
        if self._sort_column is None:
            return
        self.layoutAboutToBeChanged.emit()
        self._sort_column = None
        self._sort_order = Qt.SortOrder.AscendingOrder
        self._apply_filter()
        self.layoutChanged.emit()

    def sort(self, column: int, order: Qt.SortOrder = Qt.SortOrder.AscendingOrder) -> None:
        """表头点击排序；``column < 0`` 时清除列排序。"""
        if column < 0:
            self.clear_column_sort()
            return
        self.layoutAboutToBeChanged.emit()
        self._sort_column = column
        self._sort_order = order
        self._apply_filter()
        self.layoutChanged.emit()

    def set_directory_visibility(self, policy: DirectoryVisibilityPolicy | None) -> None:
        self._visibility = policy

    def notify_file_content_synced(self, node_id: str) -> None:
        """
        节点 ``extra`` 或内容变更后刷新当前列表中的对应行（如图标），不整表 reset。

        仅当 ``node_id`` 为当前文件夹直接子项时生效。
        """
        fresh = self._vfs.get(node_id)
        if fresh is None:
            return
        row_in_all = next((i for i, n in enumerate(self._all_rows) if n.id == node_id), None)
        if row_in_all is None:
            return
        self._all_rows[row_in_all] = fresh
        row_in_view = next((j for j, n in enumerate(self._rows) if n.id == node_id), None)
        if row_in_view is None:
            return
        self._rows[row_in_view] = fresh
        top_left = self.index(row_in_view, 0)
        bottom_right = self.index(row_in_view, self.columnCount() - 1)
        self.dataChanged.emit(
            top_left,
            bottom_right,
            [
                Qt.ItemDataRole.DisplayRole,
                Qt.ItemDataRole.DecorationRole,
            ],
        )

    def _reload(self) -> None:
        rows = list(self._vfs.list_children_ordered(self._folder_id))
        if self._visibility is not None:
            rows = self._visibility.filter_nodes(rows, self._vfs)
        self._all_rows = rows
        self._apply_filter()

    @staticmethod
    def _row_sort_key(node: NodeDTO, column: int) -> tuple:
        """列排序键；同值时以名称稳定次序。"""
        name_key = node.name.lower()
        if column == 0:
            return (name_key,)
        if column == 1:
            return (_type_label(node).lower(), name_key)
        if column == 2:
            size = node.size_bytes if node.is_file and node.size_bytes is not None else -1
            return (size, name_key)
        if column == 3:
            return (node.updated_at, name_key)
        return (name_key,)

    def _apply_filter(self) -> None:
        if not self._filter_lower:
            base = list(self._all_rows)
        else:
            base = [n for n in self._all_rows if self._filter_lower in n.name.lower()]
        if self._sort_column is None:
            self._rows = base
            return
        reverse = self._sort_order == Qt.SortOrder.DescendingOrder
        col = self._sort_column
        self._rows = sorted(base, key=lambda n: self._row_sort_key(n, col), reverse=reverse)

    def rowCount(self, parent: QModelIndex = QModelIndex()) -> int:  # type: ignore[assignment]
        if parent.isValid():
            return 0
        return len(self._rows)

    def columnCount(self, parent: QModelIndex = QModelIndex()) -> int:  # type: ignore[assignment]
        return 4

    def data(self, index: QModelIndex, role: int = Qt.ItemDataRole.DisplayRole) -> Any:  # type: ignore[assignment]
        if not index.isValid():
            return None
        node = self._rows[index.row()]
        col = index.column()
        if role == Qt.ItemDataRole.ToolTipRole:
            return None
        if role == Qt.ItemDataRole.DisplayRole:
            if col == 0:
                return node.name
            if col == 1:
                return _type_label(node)
            if col == 2:
                return _human_size(node.size_bytes) if node.is_file else ""
            if col == 3:
                return _format_local_datetime(node.updated_at)
        if role == Qt.ItemDataRole.DecorationRole and col == 0:
            return self._icons.icon_for_node(
                name=node.name,
                kind=node.kind.value,
                mime_type=node.mime_type,
                extra=dict(node.extra),
            )
        if role == Qt.ItemDataRole.UserRole:
            return node.id
        return None

    def headerData(
        self,
        section: int,
        orientation: Qt.Orientation,
        role: int = Qt.ItemDataRole.DisplayRole,
    ) -> Any:
        if orientation == Qt.Orientation.Horizontal and role == Qt.ItemDataRole.DisplayRole:
            return self.HEADERS[section]
        return None

    def node_at_row(self, row: int) -> NodeDTO | None:
        if 0 <= row < len(self._rows):
            return self._rows[row]
        return None

    @property
    def folder_id(self) -> str:
        return self._folder_id


class FolderBrowseTab(QWidget):
    """
    展示某文件夹直接子项的表格视图；单击行由 ``host`` 打开子文件夹或文件。

    顶栏为单行：「上一级」、可横向滚动的路径面包屑（``›`` 分隔）、右侧固定宽度名称筛选框，
    布局与视觉参考 py-tplx ``FolderViewTab``，避免搜索框占满整行。
    表格支持点击列头排序；默认不启用列排序，子项顺序与目录树一致（``order_index``）。
    切换当前浏览的文件夹时会清空名称筛选与列排序，避免沿用上级的关键字导致子目录「似乎缺项」。

    ``navigated`` 在目录切换时发出，供主窗口更新 Tab 标题与 ``fx_tab_key``。

    当前使用独立的 ``_FolderTableModel``（表格列与懒加载策略与 ``VfsTreeModel`` 不同）；
    与树视图的同步依赖 ``MainWindow._refresh_folder_tabs_listing``；若要合并为同一模型需额外的
    QAbstractProxyModel/适配层，改动面大，暂不实施。
    """

    navigated = Signal(str, str)  # folder_id, tab_title

    def __init__(
        self,
        folder_node_id: str,
        vfs: VirtualFsService,
        icons: FileIconRegistry,
        host: QWidget,
        parent: QWidget | None = None,
        *,
        action_registry: ActionRegistry | None = None,
        directory_visibility: DirectoryVisibilityPolicy | None = None,
    ) -> None:
        super().__init__(parent)
        self.setObjectName("FolderBrowseTab")
        self._vfs = vfs
        self._icons = icons
        self._host = host
        self._action_registry = action_registry
        self._visibility = directory_visibility
        self._model = _FolderTableModel(
            vfs,
            folder_node_id,
            icons,
            directory_visibility=directory_visibility,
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

        self._crumb_scroll = QScrollArea(top_bar)
        self._crumb_scroll.setObjectName("folderBrowseCrumbScroll")
        self._crumb_scroll.setFrameShape(QFrame.Shape.NoFrame)
        self._crumb_scroll.setWidgetResizable(True)
        self._crumb_scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAsNeeded)
        self._crumb_scroll.setVerticalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self._crumb_scroll.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
        self._crumb_scroll.setFixedHeight(30)
        self._crumb_scroll.setFocusPolicy(Qt.FocusPolicy.NoFocus)

        self._crumb_inner = QWidget()
        self._crumb_inner.setSizePolicy(QSizePolicy.Policy.MinimumExpanding, QSizePolicy.Policy.Fixed)
        self._crumb_layout = QHBoxLayout(self._crumb_inner)
        self._crumb_layout.setContentsMargins(0, 0, 0, 0)
        self._crumb_layout.setSpacing(2)
        self._crumb_scroll.setWidget(self._crumb_inner)
        top.addWidget(self._crumb_scroll, stretch=1)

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
        if not nodes:
            cur = self._vfs.get(self._model.folder_id)
            if cur is not None:
                nodes = [cur]
        m = QMenu(self)
        ctx = ActionContext(vfs=self._vfs, host=self._host, selected_nodes=nodes)
        self._action_registry.populate_menu(m, ctx)
        m.exec(self._table.viewport().mapToGlobal(pos))

    def _tab_title_for_folder(self, folder_id: str) -> str:
        if folder_id == ROOT_NODE_ID:
            return "工作空间"
        n = self._vfs.get(folder_id)
        return n.name if n is not None else folder_id

    @property
    def folder_id(self) -> str:
        """当前浏览的文件夹节点 id。"""
        return self._model.folder_id

    def _emit_nav_title(self) -> None:
        fid = self._model.folder_id
        self.navigated.emit(fid, self._tab_title_for_folder(fid))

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

    def _path_segments(self, folder_id: str) -> list[tuple[str, str]]:
        """自根到当前 (标题, 节点 id)；隐藏路径段在非调试模式下不展示。"""
        chain: list[tuple[str, str]] = []
        cur: str | None = folder_id
        while cur:
            n = self._vfs.get(cur)
            if n is None:
                break
            chain.append((n.name if cur != ROOT_NODE_ID else "工作空间", cur))
            cur = n.parent_id
        chain.reverse()
        if self._visibility is None or self._visibility.show_all:
            return chain
        return [(title, nid) for title, nid in chain if not self._visibility.is_obscured(nid, self._vfs)]

    def _visible_parent_id(self, folder_id: str) -> str | None:
        """上一级可见文件夹；根之上为 None。"""
        n = self._vfs.get(folder_id)
        if n is None or n.parent_id is None:
            return None
        if self._visibility is None or self._visibility.show_all:
            return n.parent_id
        return self._visibility.nearest_visible_ancestor_id(folder_id, self._vfs)

    def _rebuild_breadcrumbs(self) -> None:
        while self._crumb_layout.count():
            item = self._crumb_layout.takeAt(0)
            w = item.widget()
            if w is not None:
                w.deleteLater()

        segments = self._path_segments(self._model.folder_id)
        for i, (title, nid) in enumerate(segments):
            if i > 0:
                sep = QLabel("›", self._crumb_inner)
                sep.setObjectName("folderBrowseCrumbSep")
                sep.setAlignment(Qt.AlignmentFlag.AlignCenter)
                sep.setFixedWidth(14)
                sep.setContentsMargins(0, 0, 0, 0)
                self._crumb_layout.addWidget(sep, alignment=Qt.AlignmentFlag.AlignVCenter)
            btn = QPushButton(title, self._crumb_inner)
            btn.setObjectName("folderBrowseCrumbBtn")
            btn.setFlat(True)
            btn.setCursor(Qt.CursorShape.PointingHandCursor)
            btn.setSizePolicy(QSizePolicy.Policy.Minimum, QSizePolicy.Policy.Fixed)
            btn.clicked.connect(lambda checked=False, x=nid: self._navigate_to(x))
            self._crumb_layout.addWidget(btn, alignment=Qt.AlignmentFlag.AlignVCenter)
        self._crumb_layout.addStretch(1)

        at_root = self._model.folder_id == ROOT_NODE_ID
        self._up_btn.setEnabled(not at_root)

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
        pid = self._visible_parent_id(self._model.folder_id)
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
        opener = getattr(self._host, "open_tree_node", None)
        if callable(opener):
            opener(node.id)

    def notify_file_content_synced(self, node_id: str) -> None:
        """虚拟文件元数据/内容变更后刷新列表行图标等（与目录树 ``notify_file_content_synced`` 对齐）。"""
        self._model.notify_file_content_synced(node_id)

    def refresh_listing(self) -> None:
        """VFS 变更后刷新当前目录列表与面包屑文案。"""
        self._redirect_if_current_obscured()
        fid = self._model.folder_id
        self._model.set_folder_id(fid)
        self._rebuild_breadcrumbs()
