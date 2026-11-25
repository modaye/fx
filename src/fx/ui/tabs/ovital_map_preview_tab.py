"""奥维地图预览页签。

数据流对齐 DWG 预览：后台解析，主线程装入画布，关闭页签时停掉线程。
这一步只预览，不改文件。平移、缩放和点选都在画布里完成。
"""

from __future__ import annotations

from loguru import logger
from PySide6.QtCore import QCoreApplication, QEvent, QSize, Qt, QTimer
from PySide6.QtGui import QBrush, QIcon
from PySide6.QtWidgets import (
    QCheckBox,
    QComboBox,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QMessageBox,
    QPushButton,
    QSplitter,
    QStackedWidget,
    QTreeWidget,
    QTreeWidgetItem,
    QVBoxLayout,
    QWidget,
)

from fx.services.ovital.model import GeometryKind, MapDocument, MapFeature, SourceCrs
from fx.services.virtual_fs import VirtualFsService
from fx.ui.host_shell import HostShell
from fx.ui.icons import Icons
from fx.ui.signals import AppSignals
from fx.ui.tabs.preview_toolbar_styles import TOOLBAR_BUTTON_STYLE
from fx.ui.theme import tree_branch_expander_stylesheet
from fx.ui.widgets.busy_indicator import BusyLoadingPanel
from fx.ui.widgets.ovital_map_canvas import OvitalMapCanvas
from fx.ui.workers.ovital_map_load_worker import OvitalMapLoadWorker

__all__ = ["OvitalMapPreviewTab"]

_ROLE_ID = Qt.ItemDataRole.UserRole
_ROLE_KIND = Qt.ItemDataRole.UserRole + 1
_STATUS_TIMEOUT_MS = 5000


class OvitalMapPreviewTab(QWidget):
    """虚拟文件节点上的 ``.ovkml`` / ``.kml`` / ``.ovobj`` 预览。"""

    def __init__(self, node_id: str, vfs: VirtualFsService, host: HostShell) -> None:
        super().__init__(None)
        self._node_id = node_id
        self._vfs = vfs
        self._host = host
        self._signals: AppSignals = host.signals
        self._worker: OvitalMapLoadWorker | None = None
        self._document: MapDocument | None = None
        self._load_seq = 0
        self._disposed = False
        self._prepare_destroy_done = False
        self._syncing = False
        self._items_by_id: dict[str, QTreeWidgetItem] = {}

        node = self._vfs.get(self._node_id)
        self._display_name = node.name if node is not None else node_id

        self._setup_ui()
        QTimer.singleShot(0, self._begin_load)

    @property
    def display_name(self) -> str:
        """页签标题用的文件名。"""
        return self._display_name

    @property
    def document(self) -> MapDocument | None:
        """解析完成的地图。加载中或失败时为 ``None``。"""
        return self._document

    @property
    def feature_count(self) -> int:
        """已显示的地物数量。"""
        return 0 if self._document is None else len(self._document.features)

    def _setup_ui(self) -> None:
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(0)

        self._stack = QStackedWidget(self)
        self._busy = BusyLoadingPanel(
            self._stack,
            title="正在加载地图",
            subtitle="对象较多时需要几秒钟；界面就绪后将自动显示。",
            show_bar=True,
        )
        self._content = QWidget(self._stack)
        self._build_content(self._content)
        self._stack.addWidget(self._busy)
        self._stack.addWidget(self._content)
        layout.addWidget(self._stack)
        self._stack.setCurrentWidget(self._busy)

    def _build_content(self, parent: QWidget) -> None:
        layout = QVBoxLayout(parent)
        layout.setContentsMargins(8, 8, 8, 8)
        layout.setSpacing(8)

        toolbar = QHBoxLayout()
        toolbar.setSpacing(6)
        self._fit_button = self._tool_button("适应范围", self._canvas_fit)
        self._zoom_in_button = self._tool_button("放大", lambda: self._canvas.zoom_by(1.25))
        self._zoom_out_button = self._tool_button("缩小", lambda: self._canvas.zoom_by(1 / 1.25))
        self._labels = QCheckBox("显示标注", parent)
        self._labels.setChecked(True)
        self._imagery = QCheckBox("卫星影像", parent)
        self._imagery.setChecked(True)
        self._imagery.setToolTip("Esri 全球影像，Web 墨卡托。没有网络时仍显示线路。")
        self._flat = QCheckBox("走廊放平", parent)
        self._flat.setChecked(True)
        self._flat.setToolTip("把最长线路转到水平方向，起点在左、终点在右。")
        self._crs = QComboBox(parent)
        self._crs.addItem("坐标系：跟随文件", None)
        self._crs.addItem("按 WGS84", SourceCrs.WGS84)
        self._crs.addItem("按 CGCS2000", SourceCrs.CGCS2000)
        self._crs.addItem("按 GCJ-02", SourceCrs.GCJ02)
        self._crs.setToolTip("文件标成 CGCS2000 时和 WGS84 几乎重合。只有实际是火星坐标时才选 GCJ-02。")
        self._summary = QLabel("", parent)
        self._summary.setStyleSheet("color: #616161;")
        toolbar.addWidget(self._fit_button)
        toolbar.addWidget(self._zoom_in_button)
        toolbar.addWidget(self._zoom_out_button)
        toolbar.addWidget(self._labels)
        toolbar.addWidget(self._imagery)
        toolbar.addWidget(self._flat)
        toolbar.addWidget(self._crs)
        toolbar.addStretch(1)
        toolbar.addWidget(self._summary)
        layout.addLayout(toolbar)

        splitter = QSplitter(Qt.Orientation.Horizontal, parent)
        side = QWidget(splitter)
        side_layout = QVBoxLayout(side)
        side_layout.setContentsMargins(0, 0, 0, 0)
        side_layout.setSpacing(6)
        self._filter = QLineEdit(side)
        self._filter.setPlaceholderText("筛选名称")
        self._filter.textChanged.connect(self._apply_filter)
        self._tree = QTreeWidget(side)
        self._tree.setHeaderHidden(True)
        self._tree.setIndentation(16)
        self._tree.setIconSize(QSize(16, 16))
        self._tree.setUniformRowHeights(True)
        # 展开状态由单击自己管，双击不再重复翻转。
        self._tree.setExpandsOnDoubleClick(False)
        # 默认样式下分支展开箭头会被主题抹掉，看不出文件夹是开还是合。
        branch_qss = tree_branch_expander_stylesheet()
        if branch_qss:
            self._tree.setStyleSheet(branch_qss)
        self._tree.currentItemChanged.connect(self._on_tree_current_changed)
        self._tree.itemClicked.connect(self._on_tree_item_clicked)
        self._tree.itemDoubleClicked.connect(self._on_tree_double_clicked)
        side_layout.addWidget(self._filter)
        side_layout.addWidget(self._tree, 1)

        self._canvas = OvitalMapCanvas(splitter)
        self._canvas.feature_selected.connect(self._on_canvas_selected)
        self._labels.toggled.connect(self._canvas.set_labels_visible)
        self._imagery.toggled.connect(self._canvas.set_basemap_enabled)
        self._flat.toggled.connect(self._canvas.set_corridor_flat)
        self._crs.currentIndexChanged.connect(self._on_crs_changed)
        splitter.addWidget(side)
        splitter.addWidget(self._canvas)
        splitter.setStretchFactor(0, 0)
        splitter.setStretchFactor(1, 1)
        splitter.setSizes([240, 720])
        layout.addWidget(splitter, 1)

    def _tool_button(self, text: str, slot) -> QPushButton:  # noqa: ANN001
        button = QPushButton(text, self)
        button.setStyleSheet(TOOLBAR_BUTTON_STYLE)
        button.setCursor(Qt.CursorShape.PointingHandCursor)
        button.clicked.connect(slot)
        return button

    def _emit_status(self, message: str, timeout_ms: int = _STATUS_TIMEOUT_MS) -> None:
        self._signals.status_message.emit(message, timeout_ms)

    def _begin_load(self) -> None:
        """启动后台解析。页签已经释放时不再启动，避免延迟触发的定时器空跑。"""
        if self._disposed:
            return
        self._load_seq += 1
        seq = self._load_seq
        worker = OvitalMapLoadWorker(self._vfs, self._node_id, self._display_name, self)
        self._worker = worker
        worker.finished_ok.connect(lambda document, s=seq: self._on_loaded(document, s))
        worker.failed.connect(lambda message, s=seq: self._on_failed(message, s))
        worker.finished.connect(self._on_worker_finished)
        worker.start()

    def _on_loaded(self, document: object, seq: int) -> None:
        if self._disposed or seq != self._load_seq or not isinstance(document, MapDocument):
            return
        self._document = document
        self._canvas.set_document(document)
        self._flat.setEnabled(self._canvas.has_corridor)
        self._fill_tree(document)
        count = len(document.features)
        self._summary.setText(f"{count} 个对象，{document.point_count} 个点")
        self._summary.setToolTip(document.coordinate_note)
        self._stack.setCurrentWidget(self._content)
        self._emit_status(f"已打开地图 {self._display_name}，{document.coordinate_note}")

    def _on_failed(self, message: str, seq: int) -> None:
        if self._disposed or seq != self._load_seq:
            return
        self._stack.setCurrentWidget(self._content)
        self._summary.setText("未能显示")
        self._emit_status(message, 8000)
        QMessageBox.warning(self, "打开地图失败", message)

    def _on_worker_finished(self) -> None:
        worker, self._worker = self._worker, None
        if worker is not None:
            worker.deleteLater()

    def _fill_tree(self, document: MapDocument) -> None:
        self._tree.clear()
        self._items_by_id.clear()
        folders: dict[str, QTreeWidgetItem] = {}
        for feature in document.features:
            parent = self._folder_item(folders, feature.folder)
            item = QTreeWidgetItem(parent, [feature.name])
            item.setData(0, _ROLE_ID, feature.id)
            item.setData(0, _ROLE_KIND, "feature")
            item.setIcon(0, _feature_icon(feature))
            item.setToolTip(0, _feature_tip(feature))
            item.setForeground(0, QBrush(self._canvas.color_for_folder(feature.folder or feature.id)))
            self._items_by_id[feature.id] = item
        # 文件夹是「工程 / 工程 / 分组」多层嵌套，地物常在第 3 层。
        # 只展开一层等于只露出几个空文件夹，因此这里全部展开，用户再按需收起。
        self._tree.expandAll()

    def _folder_item(self, folders: dict[str, QTreeWidgetItem], folder: str) -> QTreeWidgetItem:
        """按 ``父级 / 子级`` 建出文件夹节点。没有文件夹时挂在树根上。"""
        parent = self._tree.invisibleRootItem()
        if not folder:
            return parent
        built = ""
        for part in folder.split(" / "):
            built = part if not built else f"{built} / {part}"
            found = folders.get(built)
            if found is None:
                found = QTreeWidgetItem(parent, [part])
                found.setData(0, _ROLE_KIND, "folder")
                found.setIcon(0, Icons.map_folder())
                if built == folder:
                    found.setForeground(0, QBrush(self._canvas.color_for_folder(folder)))
                folders[built] = found
            parent = found
        return parent

    def _apply_filter(self, text: str) -> None:
        """按名称留下地物。文件夹在还有可见子项时才显示。"""
        key = text.strip().casefold()
        if key:
            self._tree.expandAll()

        def walk(item: QTreeWidgetItem) -> bool:
            if item.data(0, _ROLE_KIND) == "folder":
                visible = any(walk(item.child(index)) for index in range(item.childCount()))
                item.setHidden(bool(key) and not visible)
                return not item.isHidden()
            matched = not key or key in item.text(0).casefold()
            item.setHidden(not matched)
            return matched

        root = self._tree.invisibleRootItem()
        for index in range(root.childCount()):
            walk(root.child(index))

    def _on_tree_current_changed(self, current: QTreeWidgetItem | None, _previous: QTreeWidgetItem | None) -> None:
        if self._syncing or current is None:
            return
        # 只有地物才在画布上选中。文件夹没有 id，点它不应清掉当前选中。
        feature_id = current.data(0, _ROLE_ID)
        if not isinstance(feature_id, str) or not feature_id:
            return
        self._syncing = True
        try:
            self._canvas.select_feature(feature_id)
        finally:
            self._syncing = False

    def _on_tree_item_clicked(self, item: QTreeWidgetItem, _column: int) -> None:
        """
        单击文件夹展开或收起。

        默认 ``QTreeWidget`` 只双击才展开，而这里的文件夹藏了三层，
        用户点上去没反应会以为坏了。双击时 Qt 还会再切一次，所以这里
        关掉 ``expandsOnDoubleClick``，只保留单击切换，避免两次翻转抵消。
        """
        if item.data(0, _ROLE_KIND) == "folder":
            item.setExpanded(not item.isExpanded())

    def _on_tree_double_clicked(self, item: QTreeWidgetItem, _column: int) -> None:
        """双击只对地物聚焦；文件夹的双击交给展开逻辑，不移动视野。"""
        feature_id = item.data(0, _ROLE_ID)
        if isinstance(feature_id, str) and feature_id:
            self._canvas.focus_feature(feature_id)

    def _on_canvas_selected(self, feature_id: str) -> None:
        if self._syncing:
            return
        self._syncing = True
        try:
            item = self._items_by_id.get(feature_id)
            if item is None:
                self._tree.clearSelection()
                self._tree.setCurrentItem(None)
                return
            self._tree.setCurrentItem(item)
            self._tree.scrollToItem(item)
        finally:
            self._syncing = False

    def _canvas_fit(self) -> None:
        self._canvas.fit_view()

    def _on_crs_changed(self, _index: int) -> None:
        choice = self._crs.currentData()
        self._canvas.set_source_crs(choice if isinstance(choice, SourceCrs) else None)

    def event(self, event: QEvent) -> bool:  # type: ignore[override]
        """``deleteLater`` 不一定走 ``closeEvent``。析构前先停掉解析线程。"""
        if event.type() == QEvent.Type.DeferredDelete:
            self.prepare_destroy()
        return super().event(event)

    def prepare_destroy(self) -> None:
        """
        页签从标签栏移除前停掉后台解析。

        可重复调用。线程还在扫大文件时请求中断，并给它几秒把当前字节扫完。
        """
        if self._prepare_destroy_done:
            return
        self._prepare_destroy_done = True
        self._disposed = True
        self._load_seq += 1
        worker = self._worker
        self._worker = None
        if worker is not None:
            worker.requestInterruption()
            if worker.isRunning() and not worker.wait(5000):
                logger.warning("奥维地图解析线程未在 5 秒内结束: node_id={}", self._node_id)
            worker.deleteLater()
        QCoreApplication.removePostedEvents(self)


def _feature_icon(feature: MapFeature) -> QIcon:
    """按几何类型选图标：点是塔位、面是范围、其余是线。"""
    kinds = {part.kind for part in feature.parts}
    if kinds == {GeometryKind.POINT}:
        return Icons.map_point()
    if GeometryKind.RING in kinds and GeometryKind.LINE not in kinds:
        return Icons.map_area()
    return Icons.map_line()


def _feature_tip(feature: MapFeature) -> str:
    """对象列表里的提示：点、线或面，以及坐标个数。"""
    kinds = {part.kind for part in feature.parts}
    if kinds == {GeometryKind.POINT}:
        label = "点"
    elif GeometryKind.RING in kinds and GeometryKind.LINE not in kinds:
        label = "面"
    else:
        label = "线"
    return f"{label} · {feature.point_count} 个坐标"
