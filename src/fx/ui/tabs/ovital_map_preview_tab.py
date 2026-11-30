"""奥维地图预览页签。

数据流对齐 DWG 预览：后台解析，主线程装入画布，关闭页签时停掉线程。
这一步只预览，不改文件。平移、缩放和点选都在画布里完成。
"""

from __future__ import annotations

import warnings
from dataclasses import replace
from pathlib import Path

from loguru import logger
from PySide6.QtCore import QCoreApplication, QEvent, QSize, Qt, QTimer
from PySide6.QtGui import QBrush, QIcon
from PySide6.QtWidgets import (
    QCheckBox,
    QComboBox,
    QDialog,
    QFileDialog,
    QHBoxLayout,
    QInputDialog,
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

from fx.domain.windows_filename import sanitize_windows_filename
from fx.services.map_annotations import (
    AnnotationDocument,
    merge_annotations_into_kml,
    read_annotations_from_kml,
)
from fx.services.map_annotations.symbols import default_symbol_library
from fx.services.ovital.model import GeometryKind, MapDocument, MapFeature, SourceCrs
from fx.services.virtual_fs import ROOT_NODE_ID, VirtualFsService
from fx.ui.dialogs.map_export_settings_dialog import MapExportSettingsDialog
from fx.ui.dialogs.text_box_editor_dialog import TextBoxEditorDialog
from fx.ui.document_actions.common import notify_vfs_file_created
from fx.ui.host_shell import HostShell
from fx.ui.icons import Icons
from fx.ui.signals import AppSignals
from fx.ui.tabs.preview_toolbar_styles import TOOLBAR_BUTTON_STYLE
from fx.ui.theme import tree_branch_expander_stylesheet
from fx.ui.user_preferences import read_file_conflict_strategy
from fx.ui.widgets.annotation_controller import AnnotationController, InteractionMode
from fx.ui.widgets.busy_indicator import BusyLoadingPanel
from fx.ui.widgets.ovital_map_canvas import OvitalMapCanvas
from fx.ui.widgets.symbol_palette import SymbolPalette
from fx.ui.workers.map_export_worker import MapExportWorker
from fx.ui.workers.ovital_map_load_worker import OvitalMapLoadWorker

__all__ = ["OvitalMapPreviewTab"]

_ROLE_ID = Qt.ItemDataRole.UserRole
_ROLE_KIND = Qt.ItemDataRole.UserRole + 1
_STATUS_TIMEOUT_MS = 5000
_EXPORT_SHUTDOWN_WAIT_MS = 8000
"""关页签时等导出线程收尾的上限。导出里有同步网络请求，给足时间但不无限等。"""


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
        self._annotations: AnnotationController | None = None
        self._raw_bytes = b""
        self._dirty_annotations = False
        self._export_worker: MapExportWorker | None = None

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
        self._fit_button = self._tool_button("适应范围", self._canvas_fit)
        self._zoom_in_button = self._tool_button("放大", lambda: self._canvas.zoom_by(1.25))
        self._zoom_out_button = self._tool_button("缩小", lambda: self._canvas.zoom_by(1 / 1.25))
        self._select_button = self._tool_button("框选导出", self._begin_region_select)
        self._select_button.setToolTip("拖出一个矩形，导出该范围内的渲染图")
        self._text_button = self._tool_button("添加说明框", self._add_text_box)
        self._text_button.setToolTip("在图幅上添加一块可编辑说明文字，位置贴角固定")
        self._save_button = self._tool_button("保存标注", self._save_annotations)
        self._save_button.setToolTip("把标注写回 KML 文件")
        self._save_button.setEnabled(False)
        toolbar.addWidget(self._fit_button)
        toolbar.addWidget(self._zoom_in_button)
        toolbar.addWidget(self._zoom_out_button)
        toolbar.addWidget(self._select_button)
        toolbar.addWidget(self._text_button)
        toolbar.addWidget(self._save_button)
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

        # 左侧上半是符号面板（可拖到画布），下半是对象列表。
        # 用竖向 splitter 分隔：做布置的人更关心符号，审图的人更关心对象树。
        side_splitter = QSplitter(Qt.Orientation.Vertical, side)
        self._palette = SymbolPalette(side_splitter)
        self._palette.set_library(default_symbol_library())
        self._palette.add_custom_requested.connect(self._on_add_custom_symbol)
        self._palette.delete_custom_requested.connect(self._on_delete_custom_symbol)
        self._palette.add_requested.connect(self._on_add_symbol_at_center)

        tree_box = QWidget(side_splitter)
        tree_layout = QVBoxLayout(tree_box)
        tree_layout.setContentsMargins(0, 0, 0, 0)
        tree_layout.setSpacing(4)
        tree_layout.addWidget(self._filter)
        tree_layout.addWidget(self._tree, 1)

        side_splitter.addWidget(self._palette)
        side_splitter.addWidget(tree_box)
        side_splitter.setSizes([300, 400])
        side_layout.addWidget(side_splitter, 1)

        self._canvas = OvitalMapCanvas(splitter)
        self._canvas.feature_selected.connect(self._on_canvas_selected)
        self._canvas.annotation_changed.connect(self._on_annotation_changed)
        self._canvas.region_selected.connect(self._on_region_selected)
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

    def _tool_button(self, text: str, slot) -> QPushButton:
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
        worker.finished_ok.connect(lambda document, payload, s=seq: self._on_loaded(document, payload, s))
        worker.failed.connect(lambda message, s=seq: self._on_failed(message, s))
        worker.finished.connect(self._on_worker_finished)
        worker.start()

    def _on_loaded(self, document: object, payload: object, seq: int) -> None:
        if self._disposed or seq != self._load_seq or not isinstance(document, MapDocument):
            return
        self._document = document
        self._raw_bytes = payload if isinstance(payload, bytes) else b""
        self._canvas.set_document(document)
        self._flat.setEnabled(self._canvas.has_corridor)
        self._fill_tree(document)
        count = len(document.features)
        self._summary.setText(f"{count} 个对象，{document.point_count} 个点")
        self._summary.setToolTip(document.coordinate_note)
        self._enable_annotation_layer()
        self._stack.setCurrentWidget(self._content)
        self._emit_status(f"已打开地图 {self._display_name}，{document.coordinate_note}")

    # ------------------------------------------------------------- 标注层

    def _enable_annotation_layer(self) -> None:
        """
        打开标注层并从文件里读回已有标注。

        只有 KML 能写回：``.ovobj`` 是奥维的二进制格式，改动风险高且没有
        公开规格，因此对它只读预览，工具栏上的标注按钮全部禁用。
        """
        annotations = read_annotations_from_kml(self._raw_bytes) if self._can_edit_annotations else AnnotationDocument()
        self._annotations = self._canvas.enable_annotations(default_symbol_library(), annotations)
        writable = self._can_edit_annotations
        self._save_button.setEnabled(False)
        self._select_button.setEnabled(writable)
        self._text_button.setEnabled(writable)
        if not writable:
            self._emit_status("这份文件不支持写回标注：只有 .kml / .ovkml 可以，.ovobj 仅预览。", 8000)
            return
        if not annotations.is_empty:
            self._emit_status(f"已读取 {len(annotations.pins)} 个标注、{len(annotations.texts)} 个说明框。")

    @property
    def _can_edit_annotations(self) -> bool:
        """当前文件是否支持写回标注。"""
        return Path(self._display_name).suffix.lower() in {".kml", ".ovkml"}

    def _on_annotation_changed(self) -> None:
        """标注被修改：启用保存按钮，并在提示栏显示数量。"""
        self._save_button.setEnabled(self._can_edit_annotations)
        self._dirty_annotations = True

    def _on_add_symbol_at_center(self, symbol_key: str) -> None:
        """双击符号面板时把图钉放在视口中心。"""
        if self._annotations is None:
            return
        if self._annotations.add_pin(symbol_key) is not None:
            self._on_annotation_changed()

    def _on_add_custom_symbol(self) -> None:
        """选择图片上传为自定义符号。"""
        path, _selected = QFileDialog.getOpenFileName(
            self,
            "选择图标图片",
            "",
            "图片文件 (*.png *.jpg *.jpeg *.bmp *.webp)",
        )
        if not path:
            return
        label, accepted = QInputDialog.getText(self, "图标名称", "给它起个名字（会显示在图例里）：")
        if not accepted:
            return
        try:
            default_symbol_library().add_custom(Path(path), label=label.strip() or Path(path).stem)
        except ValueError as exc:
            QMessageBox.warning(self, "无法添加图标", str(exc))
            return
        self._palette.refresh()
        self._canvas.update()
        self._emit_status("已添加自定义图标。")

    def _on_delete_custom_symbol(self, key: str) -> None:
        """删除自定义符号。图上已有的该符号会降级成占位图标。"""
        answer = QMessageBox.question(
            self,
            "删除图标",
            "删除这个自定义图标？\n\n已经放在图上的该图标会变成灰色占位标记，不会被移除。",
        )
        if answer != QMessageBox.StandardButton.Yes:
            return
        if default_symbol_library().remove_custom(key):
            self._palette.refresh()
            self._canvas.update()
            self._emit_status("已删除自定义图标。")

    def _add_text_box(self) -> None:
        """
        添加一块说明文字。

        位置贴图幅左下角（与参考图的「工程简要说明」一致），内容在这里编辑，
        想调整贴角位置可在保存后重新打开编辑。
        """
        if self._annotations is None:
            return
        dialog = TextBoxEditorDialog(self)
        if dialog.exec() != QDialog.DialogCode.Accepted:
            return
        box = dialog.text_box()
        self._annotations.document.texts.append(box)
        self._canvas.update()
        self._on_annotation_changed()
        self._emit_status("已添加说明框。")

    def _save_annotations(self) -> None:
        """把标注写回 KML。"""
        if self._annotations is None or not self._can_edit_annotations:
            return
        try:
            merged = merge_annotations_into_kml(self._raw_bytes, self._annotations.document)
        except ValueError as exc:
            QMessageBox.warning(self, "保存失败", str(exc))
            return
        try:
            self._vfs.write_file_bytes(self._node_id, merged)
        except Exception as exc:  # noqa: BLE001
            QMessageBox.warning(self, "保存失败", f"无法写入文件：{exc}")
            return
        self._raw_bytes = merged
        self._dirty_annotations = False
        self._save_button.setEnabled(False)
        self._emit_status("标注已保存到文件。")

    def _begin_region_select(self) -> None:
        """进入框选模式。拖出矩形后自动弹出导出设置。"""
        if self._annotations is None:
            return
        self._canvas.set_annotation_mode(InteractionMode.SELECT)
        self._emit_status("请在地图上拖出要导出的范围。", 8000)

    def _on_region_selected(self, bounds: object) -> None:
        """框选完成，带着这块范围去导出。"""
        if not isinstance(bounds, tuple) or len(bounds) != 4:
            return
        self._export_with_viewport(bounds)

    def _export_with_viewport(self, viewport: tuple[float, float, float, float]) -> None:
        """
        按框选范围导出渲染图。

        导出在后台线程里做：取底图瓦片、拉周边要素都要联网，主线程做会假死。
        标注直接从画布控制器取，不用重新读文件——用户刚摆的位置就是最新的。
        """
        if self._document is None or self._annotations is None:
            return
        dialog = MapExportSettingsDialog(self, default_title=Path(self._display_name).stem)
        if dialog.exec() != QDialog.DialogCode.Accepted:
            return
        settings = dialog.settings()
        options = replace(
            settings.to_options(),
            viewport=viewport,
            annotations=self._annotations.document,
            symbols=default_symbol_library(),
        )

        name = self._default_export_name(dialog.format_suffix())
        worker = MapExportWorker(
            self._vfs,
            self._node_id,
            self._display_name,
            options,
            fetch_surroundings=settings.fetch_surroundings,
            offline_data=settings.offline_data,
            allow_network=settings.allow_network,
            parent=self,
        )
        self._export_worker = worker
        worker.progress.connect(lambda text: self._emit_status(text))
        worker.finished_ok.connect(lambda result, payload: self._on_export_done(name, result, payload))
        worker.failed.connect(lambda message: QMessageBox.warning(self, "导出失败", message))
        worker.finished.connect(worker.deleteLater)
        self._emit_status("正在按框选范围导出…")
        worker.start()

    def _default_export_name(self, suffix: str) -> str:
        """导出图的默认文件名：``原名-环境图.png``。"""
        stem = sanitize_windows_filename(Path(self._display_name).stem, fallback="未命名")
        return f"{stem}-环境图{suffix}"

    def _on_export_done(self, name: str, result: object, payload: object) -> None:
        """把导出的图落成工作区里的一个文件，并提示结果。"""
        if not isinstance(payload, bytes):
            return
        node = self._vfs.get(self._node_id)
        parent_id = node.parent_id if node is not None and node.parent_id is not None else ROOT_NODE_ID
        try:
            dto = self._vfs.write_file_resolving_name_conflict(
                parent_id,
                name,
                payload,
                conflict=read_file_conflict_strategy(),
            )
        except Exception as exc:  # noqa: BLE001
            QMessageBox.warning(self, "保存失败", str(exc))
            return
        if dto is None:
            QMessageBox.information(self, "提示", "未写入：同名文件已存在，且当前设置为「跳过」。")
            return
        notify_vfs_file_created(self._host, parent_id, dto.id)
        summary = result.summary() if hasattr(result, "summary") else ""
        self._emit_status(f"已导出：{name}", 8000)
        QMessageBox.information(self, "导出完成", f"已生成：{name}\n\n{summary}")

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
        页签从标签栏移除前停掉后台线程。

        可重复调用。两条线程都要停：

        * **解析线程**：还在扫大文件时请求中断，并给它几秒把当前字节扫完。
        * **导出线程**：可能正卡在 Overpass 请求或瓦片下载上，最长要等几十秒。
          不停它，线程会随父对象一起被销毁，Qt 报
          ``QThread: Destroyed while thread is still running`` 并可能直接崩溃。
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

        export_worker = self._export_worker
        self._export_worker = None
        if export_worker is not None:
            self._shutdown_export_worker(export_worker)

        QCoreApplication.removePostedEvents(self)

    def _shutdown_export_worker(self, worker: MapExportWorker) -> None:
        """
        停掉导出线程。

        导出线程里有同步网络请求（Overpass 最长 30 秒 × 端点个数、单张瓦片 20 秒）。
        请求中断只在关键步骤之间检查，因此给足等待时间；真等不到就只能
        断开信号后放弃引用——**不能再让它随父对象销毁**，那会崩。
        """
        worker.requestInterruption()
        # 断开信号：线程可能在等待结束后才返回，此时页签已经没了，
        # 回调打到已释放的控件上会二次崩。
        for signal in (worker.finished_ok, worker.failed, worker.progress, worker.finished):
            self._disconnect_quietly(signal)
        if worker.isRunning() and not worker.wait(_EXPORT_SHUTDOWN_WAIT_MS):
            logger.warning(
                "导出线程未在 {} 秒内结束，放弃等待: node_id={}",
                _EXPORT_SHUTDOWN_WAIT_MS / 1000,
                self._node_id,
            )
            return
        worker.deleteLater()

    @staticmethod
    def _disconnect_quietly(signal) -> None:
        """
        断开信号，未连接时静默跳过。

        不能只写 ``try: signal.disconnect() except``：PySide6 在信号没有连接时
        是打印 ``RuntimeWarning`` 而**不抛异常**，``except`` 抓不到它，
        测试与日志里会多出一串「Failed to disconnect (None) from signal」噪音。
        ``SignalInstance`` 也没有 ``receivers()`` 可查，只能用 warnings 过滤。

        参数:
            signal: 任意 ``SignalInstance``。断开失败不影响后续流程。
        """
        with warnings.catch_warnings():
            warnings.simplefilter("ignore", RuntimeWarning)
            try:
                signal.disconnect()
            except (RuntimeError, TypeError):
                # 对象已销毁时 disconnect 会抛 RuntimeError，此时也没什么可断的。
                pass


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
