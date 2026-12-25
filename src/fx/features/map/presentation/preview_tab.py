"""奥维地图预览页签。

数据流对齐 DWG 预览：后台解析，主线程装入画布，关闭页签时停掉线程。
KML 标注写回原文件；``.ovobj`` 标注写到旁路 KML，原文件保持不动。
平移、缩放和点选都在画布里完成。
"""

from __future__ import annotations

from pathlib import Path

from loguru import logger
from PySide6.QtCore import QCoreApplication, QEvent, Qt, QTimer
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
    QVBoxLayout,
    QWidget,
)

from fx.domain.scene_rules import FEATURE_OVITAL_MAP_TOOLS
from fx.features.map.application.api import (
    AnnotationDocument,
    merge_annotations_into_kml,
    read_annotations_from_kml,
)
from fx.features.map.application.api import (
    load_annotations_for_map,
    read_sidecar_annotations,
    write_sidecar_annotations,
)
from fx.features.map.presentation.drawing import default_symbol_library
from fx.features.map.application.api import MapDocument, SourceCrs
from fx.features.crossing_net.application.api import has_feature
from fx.core.vfs.service import VirtualFsService
from fx.core.events.workspace_types import (
    Origin,
    origin,
)
from fx.features.crossing_net.presentation.prefs import read_scene_rules
from fx.presentation.ports.host import HostShell, HostSignals
from fx.features.map.presentation.legend_sync import sync_library_from_session
from fx.features.map.presentation.pin_names import set_pin_group_names_visible, set_pin_name_visible
from fx.features.map.presentation.sheet_session import session_for
from fx.features.map.presentation.widgets.annotation_controller import AnnotationController, InteractionMode
from fx.ui.widgets.busy_indicator import BusyLoadingPanel
from fx.features.map.presentation.widgets.legend_panel import LegendPanel
from fx.features.map.presentation.widgets.map_name_tree import MapNameTree
from fx.features.map.presentation.widgets.map_canvas import OvitalMapCanvas
from fx.features.map.presentation.widgets.tool_rail import OvitalMapToolRail
from fx.presentation.adapters.qt_task_runtime import attach_task_worker
from fx.presentation.adapters.qt_worker_lifecycle import release_qthread
from fx.features.map.presentation.workers.ovital_map_load_worker import OvitalMapLoadWorker

#: 场景规则门控的悬浮工具键（适应范围始终显示）。
_GATED_RAIL_KEYS = (
    "select",
    "measure",
    "line",
    "curve",
    "mark",
    "style",
    "save",
)

__all__ = ["OvitalMapPreviewTab"]

_STATUS_TIMEOUT_MS = 5000
class OvitalMapPreviewTab(QWidget):
    """虚拟文件节点上的 ``.ovkml`` / ``.kml`` / ``.ovobj`` 预览。"""

    def __init__(self, node_id: str, vfs: VirtualFsService, host: HostShell) -> None:
        super().__init__(None)
        self._node_id = node_id
        self._vfs = vfs
        self._host = host
        self._signals: HostSignals = host.signals
        self._worker: OvitalMapLoadWorker | None = None
        self._document: MapDocument | None = None
        self._load_seq = 0
        self._disposed = False
        self._prepare_destroy_done = False
        self._syncing = False
        self._annotations: AnnotationController | None = None
        self._raw_bytes = b""
        self._dirty_annotations = False
        self._map_tools_enabled = has_feature(
            vfs,
            node_id,
            FEATURE_OVITAL_MAP_TOOLS,
            read_scene_rules(),
        )
        self._symbol_library = default_symbol_library()
        self._session = session_for(node_id)

        node = self._vfs.get(self._node_id)
        self._display_name = node.name if node is not None else node_id

        self._setup_ui()
        QTimer.singleShot(0, self._begin_load)

    @property
    def node_id(self) -> str:
        """对应的地图节点。"""
        return self._node_id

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

    @property
    def annotations(self) -> AnnotationController | None:
        """当前标注控制器。出图页读写同一份。"""
        return self._annotations

    @property
    def canvas(self) -> OvitalMapCanvas:
        """实时画布。出图页读取走廊旋转。"""
        return self._canvas

    @property
    def symbol_library(self):
        """本页使用的符号库。"""
        return self._symbol_library

    @property
    def map_tools_enabled(self) -> bool:
        """当前文件是否命中总平面图场景。"""
        return self._map_tools_enabled

    def begin_region_select(self) -> None:
        """进入框选。出图页点「重新框选」时调用。"""
        self._begin_region_select()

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
        self._points = QCheckBox("显示塔位", parent)
        self._points.setChecked(True)
        self._points.setToolTip("画出塔位点。关掉后只留线路。")
        self._imagery = QCheckBox("卫星影像", parent)
        self._imagery.setChecked(False)
        self._imagery.setToolTip("Esri 全球影像，Web 墨卡托。没有网络时仍显示线路。")
        self._flat = QCheckBox("走廊放平", parent)
        self._flat.setChecked(False)
        self._flat.setToolTip("把最长线路转到水平方向，起点在左、终点在右。")
        self._crs = QComboBox(parent)
        self._crs.addItem("坐标系：跟随文件", None)
        self._crs.addItem("按 WGS84", SourceCrs.WGS84)
        self._crs.addItem("按 CGCS2000", SourceCrs.CGCS2000)
        self._crs.addItem("按 GCJ-02", SourceCrs.GCJ02)
        self._crs.setToolTip("文件标成 CGCS2000 时和 WGS84 几乎重合。只有实际是火星坐标时才选 GCJ-02。")
        self._summary = QLabel("", parent)
        self._summary.setStyleSheet("color: #616161;")
        self._scene_hint = QLabel("", parent)
        self._scene_hint.setWordWrap(True)
        self._scene_hint.setStyleSheet(
            "padding: 4px 8px; background: #f5f0e8; color: #5c4a32; border-radius: 4px;"
        )
        # 顶栏只留浏览开关。图层表管画出和写名；名称树只定位项目对象和设施。
        toolbar.addWidget(self._points)
        toolbar.addWidget(self._imagery)
        toolbar.addWidget(self._flat)
        toolbar.addWidget(self._crs)
        self._top_fit = QPushButton("适应范围", parent)
        self._top_fit.setToolTip("把整条线路放进当前窗口")
        self._top_fit.clicked.connect(self._canvas_fit)
        self._top_select = QPushButton("框选导出", parent)
        self._top_select.setToolTip("拖出矩形后打开出图页。底部工具条被挡住时用这里。")
        self._top_select.clicked.connect(self._begin_region_select)
        self._lengths = QCheckBox("长度标注", parent)
        self._lengths.setChecked(self._session.show_annotation_lengths)
        self._lengths.setToolTip("手绘折线和曲线旁边的里程。关掉后线还在，只是不写长度。")
        self._lengths.toggled.connect(self._on_lengths_toggled)
        toolbar.addWidget(self._top_fit)
        toolbar.addWidget(self._top_select)
        toolbar.addWidget(self._lengths)
        toolbar.addStretch(1)
        toolbar.addWidget(self._summary)
        layout.addLayout(toolbar)
        layout.addWidget(self._scene_hint)
        self._imagery_hint = QLabel(
            "卫星影像里的道路是照片上的路，图层表关不掉。要去掉这些路，请关掉「卫星影像」。",
            parent,
        )
        self._imagery_hint.setWordWrap(True)
        self._imagery_hint.setProperty("secondary", True)
        self._imagery_hint.setVisible(False)
        layout.addWidget(self._imagery_hint)

        splitter = QSplitter(Qt.Orientation.Horizontal, parent)
        side = QWidget(splitter)
        side_layout = QVBoxLayout(side)
        side_layout.setContentsMargins(0, 0, 0, 0)
        side_layout.setSpacing(6)
        self._filter = QLineEdit(side)
        self._filter.setPlaceholderText("筛选名称")
        self._filter.textChanged.connect(self._apply_filter)
        self._name_tree = MapNameTree(side, locate=True)
        self._name_tree.bind(self._session)
        self._name_tree.feature_activated.connect(self._on_tree_feature_activated)
        self._name_tree.feature_focused.connect(self._canvas_focus_feature)
        self._name_tree.pin_label_changed.connect(self._on_pin_label_changed)
        self._name_tree.pin_group_changed.connect(self._on_pin_group_changed)
        self._name_tree.pin_delete_requested.connect(self._on_pin_delete_requested)
        self._name_tree.line_visible_changed.connect(self._on_line_visible_changed)
        self._name_tree.line_group_changed.connect(self._on_line_group_changed)
        self._tree = self._name_tree.tree
        self._session.name_visibility_changed.connect(self._on_name_visibility_changed)
        self._session.visibility_changed.connect(self._on_visibility_changed)
        self._session.legend_changed.connect(self._persist_session_sheet)
        self._session.visibility_changed.connect(self._persist_session_sheet)
        self._session.name_visibility_changed.connect(self._persist_session_sheet)
        self._legend = LegendPanel(side)
        self._legend.bind(self._session, self._symbol_library)
        self._legend.add_requested.connect(self._on_add_symbol_at_center)
        self._legend.symbol_chosen.connect(self._on_palette_symbol_chosen)
        self._legend.add_custom_requested.connect(self._on_upload_symbol)
        self._legend.delete_custom_requested.connect(self._on_delete_custom_symbol)
        self._legend.edit_symbol_requested.connect(self._on_legend_edit_symbol)
        self._legend.edit_line_requested.connect(self._on_legend_edit_line)
        self._legend.reset_symbol_requested.connect(self._on_legend_reset_symbol)
        side_split = QSplitter(Qt.Orientation.Vertical, side)
        name_box = QWidget(side_split)
        name_layout = QVBoxLayout(name_box)
        name_layout.setContentsMargins(0, 0, 0, 0)
        name_layout.setSpacing(6)
        name_layout.addWidget(self._filter)
        name_layout.addWidget(self._name_tree, 1)
        side_split.addWidget(self._legend)
        side_split.addWidget(name_box)
        side_split.setStretchFactor(0, 1)
        side_split.setStretchFactor(1, 1)
        side_split.setSizes([340, 260])
        side_layout.addWidget(side_split, 1)

        self._canvas = OvitalMapCanvas(splitter, basemap=False)
        self._tool_rail = OvitalMapToolRail(parent)
        self._session.legend_changed.connect(self._sync_library_from_session)
        self._seed_session_from_library()
        self._sync_library_from_session()
        self._fit_button = self._tool_rail.add_action("fit", "适应范围", self._canvas_fit)
        self._select_button = self._tool_rail.add_action(
            "select",
            "框选导出",
            self._begin_region_select,
            tooltip="拖出矩形后打开出图页；图例与地图页共用",
        )
        self._measure_button = self._tool_rail.add_toggle(
            "measure",
            "量距",
            self._begin_measure,
            tooltip="连续点击量折线距离，双击/Enter 结束，Esc 取消，Backspace 撤点",
        )
        self._line_button = self._tool_rail.add_toggle(
            "line",
            "画折线",
            self._begin_draw_line,
            tooltip="连续点击画折线，双击/Enter/右键结束，Esc 取消，Backspace 撤点",
        )
        self._curve_button = self._tool_rail.add_toggle(
            "curve",
            "画曲线",
            self._begin_draw_curve,
            tooltip="连续点击控制点，落库时收成平滑曲线。适合补河流和便道",
        )
        self._mark_button = self._tool_rail.add_toggle(
            "mark",
            "落点标记",
            self._begin_place_pin,
            tooltip="先选符号再单击落点；Esc 退出，Delete 删选中，可拖动调整",
        )
        self._style_button = self._tool_rail.add_action(
            "style",
            "线条样式",
            self._edit_selected_line_style,
            tooltip="先点选一条手绘折线或曲线，再改颜色、线宽和长度标注",
        )
        self._style_button.setEnabled(False)
        self._save_anno_button = self._tool_rail.add_action(
            "save",
            "保存标注",
            self._save_annotations,
            tooltip="把符号与折线写回。KML 写进原文件；.ovobj 写到旁路标注，原文件不动",
        )
        self._apply_map_tools_visibility()
        self._canvas.set_corridor_flat(False)
        self._canvas.feature_selected.connect(self._on_canvas_selected)
        self._canvas.annotation_changed.connect(self._on_annotation_changed)
        self._canvas.region_selected.connect(self._on_region_selected)
        self._points.toggled.connect(self._canvas.set_points_visible)
        self._imagery.toggled.connect(self._canvas.set_basemap_enabled)
        self._imagery.toggled.connect(self._imagery_hint.setVisible)
        self._name_tree.set_folder_color(self._canvas.color_for_folder)
        self._canvas.set_name_visibility(self._session.name_visibility())
        self._canvas.set_visible_line_keys(self._session.visible_line_keys)
        self._session.lengths_changed.connect(self._sync_lengths_check)
        self._flat.toggled.connect(self._canvas.set_corridor_flat)
        self._crs.currentIndexChanged.connect(self._on_crs_changed)
        splitter.addWidget(side)
        splitter.addWidget(self._canvas)
        splitter.setStretchFactor(0, 0)
        splitter.setStretchFactor(1, 1)
        splitter.setSizes([320, 680])
        layout.addWidget(splitter, 1)

        bottom = QHBoxLayout()
        bottom.setSpacing(8)
        bottom.addWidget(self._tool_rail, 0)
        bottom.addStretch(1)
        layout.addLayout(bottom)

    def _emit_status(self, message: str, timeout_ms: int = _STATUS_TIMEOUT_MS) -> None:
        self._signals.status_message.emit(message, timeout_ms)

    def _begin_load(self) -> None:
        """启动后台解析。页签已经释放时不再启动，避免延迟触发的定时器空跑。"""
        if self._disposed:
            return
        self._load_seq += 1
        seq = self._load_seq
        try:
            payload = self._vfs.read_file_bytes(self._node_id)
        except Exception as exc:  # noqa: BLE001
            self._on_failed(f"无法读取地图：{exc}", seq)
            return
        worker = OvitalMapLoadWorker(
            self._vfs,
            self._node_id,
            self._display_name,
            self,
            data=payload,
        )
        self._worker = worker
        worker.finished_ok.connect(lambda document, payload, s=seq: self._on_loaded(document, payload, s))
        worker.failed.connect(lambda message, s=seq: self._on_failed(message, s))
        worker.finished.connect(self._on_worker_finished)
        attach_task_worker(self, worker, name="加载奥维地图", workspace_bound=True)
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

    def _apply_map_tools_visibility(self) -> None:
        """按场景规则显示/隐藏图上工具；适应范围与浏览开关始终可用。"""
        enabled = self._map_tools_enabled
        self._tool_rail.set_actions_visible(_GATED_RAIL_KEYS, enabled)
        self._fit_button.setVisible(True)
        self._tool_rail.setVisible(True)
        self._legend.setVisible(enabled)
        self._top_select.setVisible(enabled)
        if enabled:
            self._scene_hint.hide()
            return
        folder = next(
            (
                r.folder_name
                for r in read_scene_rules()
                if FEATURE_OVITAL_MAP_TOOLS in r.feature_ids
            ),
            "总平面图",
        )
        self._scene_hint.setText(
            f"未命中「{folder}」场景：框选导出、量距与标注工具已隐藏。"
            f"把文件放进名为「{folder}」的文件夹后再打开；"
            "文件夹名可在「设置 → 场景规则设置」中修改。"
        )
        self._scene_hint.show()

    def _enable_annotation_layer(self) -> None:
        """
        打开标注层并从文件里读回已有标注。

        ``.kml`` / ``.ovkml`` 写回原文件。``.ovobj`` 不能改二进制，标注写到旁路
        KML，目录树不显示这份旁路。框选导出和量距不改文件，三种格式都能用。

        场景规则未命中时仍加载标注以便显示，但编辑入口保持隐藏。
        """
        node = self._vfs.get(self._node_id)
        if node is None:
            suffix = Path(self._display_name).suffix.lower()
            annotations = (
                read_annotations_from_kml(self._raw_bytes)
                if suffix in {".kml", ".ovkml"}
                else AnnotationDocument()
            )
        else:
            annotations = load_annotations_for_map(self._vfs, node, self._raw_bytes)
        self._annotations = self._canvas.enable_annotations(self._symbol_library, annotations)
        self._annotations.set_show_lengths(self._session.show_annotation_lengths)
        self._annotations.changed.connect(self._refresh_name_tree_pins)
        self._name_tree.set_pins(self._annotations.document.pins)
        self._name_tree.set_lines(self._annotations.document.lines)
        self._canvas.set_name_visibility(self._session.name_visibility())
        self._canvas.set_visible_line_keys(self._session.visible_line_keys)
        tools_on = self._map_tools_enabled
        self._annotations.set_tools_enabled(tools_on)
        self._annotations.status_message.connect(self._emit_status)
        self._annotations.mode_changed.connect(self._sync_rail_checked)
        self._annotations.selection_changed.connect(self._on_annotation_selection)
        self._annotations.rename_requested.connect(self._rename_selected_pin)
        for button in (
            self._select_button,
            self._measure_button,
            self._line_button,
            self._curve_button,
            self._mark_button,
            self._save_anno_button,
        ):
            button.setEnabled(tools_on)
        self._refresh_line_style_button()
        self._legend.set_editable(tools_on)
        if tools_on and self._is_ovobj:
            self._emit_status("标注存在旁路文件，原 .ovobj 保持不动。目录树不显示这份旁路。", 8000)
        elif not annotations.is_empty:
            self._emit_status(
                f"已读取 {len(annotations.pins)} 个标注、"
                f"{len(annotations.lines)} 条折线、{len(annotations.texts)} 个说明框。"
            )

    @property
    def _can_edit_annotations(self) -> bool:
        """当前文件是否支持保存标注。``.ovobj`` 走旁路 KML。"""
        return Path(self._display_name).suffix.lower() in {".kml", ".ovkml", ".ovobj"}

    @property
    def _is_ovobj(self) -> bool:
        """当前打开的是奥维二进制对象。"""
        return Path(self._display_name).suffix.lower() == ".ovobj"

    @property
    def is_dirty(self) -> bool:
        """标注改过还没保存。关闭页签时用来提示。"""
        return self._dirty_annotations

    def save(self) -> bool:
        """关闭前提示保存时调用，与工具条「保存标注」同一条路径。"""
        return self._save_annotations()

    def _on_annotation_changed(self) -> None:
        """标注被修改：记下未写回，提示可保存。"""
        self._dirty_annotations = True
        self._refresh_name_tree_pins()
        self._refresh_line_style_button()
        self._emit_status("标注已修改，尚未保存。", 4000)

    def _refresh_name_tree_pins(self) -> None:
        """图钉增减或改名后，名称树跟着换设施节点。"""
        if self._annotations is None:
            return
        self._name_tree.set_pins(self._annotations.document.pins)
        self._name_tree.set_lines(self._annotations.document.lines)

    def _on_line_visible_changed(self, line_id: str, visible: bool) -> None:
        """名称树开关一条手绘线。"""
        if self._annotations is None:
            return
        self._annotations.set_line_visible(line_id, visible)

    def _on_line_group_changed(self, visible: bool) -> None:
        """名称树整组开关手绘线。"""
        if self._annotations is None:
            return
        self._annotations.set_lines_visible(visible)

    def _on_name_visibility_changed(self) -> None:
        """名称树或出图页改了名称勾选，画布按同一份状态重画。"""
        self._canvas.set_name_visibility(self._session.name_visibility())

    def _on_lengths_toggled(self, checked: bool) -> None:
        """总开关手绘线旁边的里程。"""
        self._session.set_show_annotation_lengths(checked)
        if self._annotations is not None:
            self._annotations.set_show_lengths(checked)
        self._persist_session_sheet()

    def _sync_lengths_check(self) -> None:
        """出图页改了长度开关时，地图页勾选跟着变。"""
        checked = self._session.show_annotation_lengths
        if self._lengths.isChecked() != checked:
            self._lengths.blockSignals(True)
            self._lengths.setChecked(checked)
            self._lengths.blockSignals(False)
        if self._annotations is not None:
            self._annotations.set_show_lengths(checked)

    def _on_visibility_changed(self) -> None:
        """图例改了对象显隐，地图画布按同一份勾选重画。"""
        self._canvas.set_visible_line_keys(self._session.visible_line_keys)

    def _persist_session_sheet(self) -> None:
        """地图页改了图例或显隐，也记进同一份预览偏好。出图页没打开时下次仍按这份来。"""
        from fx.features.map.presentation.sheet_session import persist_session_sheet

        persist_session_sheet(self._session)

    def _on_pin_label_changed(self, pin_id: str, visible: bool) -> None:
        """勾选一枚设施名称。写回图钉自己的 ``show_label``，保存时进 KML。"""
        if self._annotations is None:
            return
        set_pin_name_visible(self._session, self._annotations, pin_id, visible)
        self._name_tree.refresh_checks()

    def _on_pin_group_changed(self, visible: bool) -> None:
        """整组打开或关掉设施名称。"""
        if self._annotations is None:
            return
        set_pin_group_names_visible(self._annotations, visible)
        self._name_tree.refresh_checks()

    def _on_pin_delete_requested(self, pin_id: str) -> None:
        """名称树删除一枚设施。地图上的图标一起去掉。"""
        if self._annotations is None or not self._map_tools_enabled:
            return
        self._annotations.remove_pin(pin_id)

    def _save_annotations(self) -> bool:
        """把标注写回 KML，或写入 ``.ovobj`` 的旁路文件。成功返回 ``True``。"""
        if self._annotations is None or not self._can_edit_annotations or not self._map_tools_enabled:
            return False
        self._annotations.commit_pending_draft()
        node = self._vfs.get(self._node_id)
        if node is None:
            QMessageBox.warning(self, "保存失败", "地图文件已经不在工作区里。")
            return False
        try:
            if self._is_ovobj:
                write_sidecar_annotations(self._vfs, node, self._annotations.document)
                restored = read_sidecar_annotations(self._vfs, node)
            else:
                merged = merge_annotations_into_kml(self._raw_bytes, self._annotations.document)
                with origin(Origin.MAP_ANNOTATION):
                    self._vfs.write_file_bytes(self._node_id, merged)
                self._raw_bytes = merged
                restored = load_annotations_for_map(self._vfs, node, merged)
        except ValueError as exc:
            QMessageBox.warning(self, "保存失败", str(exc))
            return False
        except Exception as exc:  # noqa: BLE001
            QMessageBox.warning(self, "保存失败", f"无法写入文件：{exc}")
            return False
        self._annotations.set_document(restored, notify=False)
        self._dirty_annotations = False
        if self._is_ovobj:
            self._emit_status("标注已保存到旁路文件，原 .ovobj 未改动。")
        else:
            self._emit_status("标注已保存到文件。")
        return True

    def _begin_region_select(self) -> None:
        """进入框选模式。拖出矩形后打开出图页。"""
        if self._annotations is None or not self._map_tools_enabled:
            return
        self._canvas.set_annotation_mode(InteractionMode.SELECT)
        self._sync_rail_checked(InteractionMode.SELECT)
        restored = False
        if self._annotations is not None:
            restored = self._annotations.restore_selection(
                self._session.viewport,
                self._session.viewport_quad,
            )
        if restored:
            self._emit_status("可拖边调整上次的范围，或重新拖一个框。松开后打开出图页。", 8000)
        else:
            self._emit_status("请在地图上拖出要导出的范围，松开后打开出图页。", 8000)

    def _sync_rail_checked(self, mode: InteractionMode) -> None:
        """工具条开关与当前交互模式对齐。"""
        mapping = {
            InteractionMode.MEASURE: "measure",
            InteractionMode.DRAW_LINE: "line",
            InteractionMode.DRAW_CURVE: "curve",
            InteractionMode.PLACE_PIN: "mark",
            InteractionMode.SELECT: "select",
        }
        active = mapping.get(mode)
        for key in ("measure", "line", "curve", "mark", "select"):
            button = self._tool_rail.button(key)
            if button is not None and button.isCheckable():
                button.setChecked(key == active)

    def _begin_measure(self) -> None:
        """切换量距模式；再点一次退出。"""
        if self._annotations is None or not self._map_tools_enabled:
            return
        if self._annotations.mode is InteractionMode.MEASURE:
            self._canvas.set_annotation_mode(InteractionMode.VIEW)
            self._sync_rail_checked(InteractionMode.VIEW)
            self._emit_status("已退出量距。")
            return
        self._canvas.set_annotation_mode(InteractionMode.MEASURE)
        self._sync_rail_checked(InteractionMode.MEASURE)
        self._emit_status("量距：连续点击，双击/Enter 结束；Esc 取消，Backspace 撤上一点。", 8000)

    def _begin_draw_line(self) -> None:
        """切换画线模式；再点一次退出。"""
        if self._annotations is None or not self._map_tools_enabled:
            return
        if self._annotations.mode is InteractionMode.DRAW_LINE:
            self._canvas.set_annotation_mode(InteractionMode.VIEW)
            self._sync_rail_checked(InteractionMode.VIEW)
            self._emit_status("已退出画线。")
            return
        self._canvas.set_annotation_mode(InteractionMode.DRAW_LINE)
        self._sync_rail_checked(InteractionMode.DRAW_LINE)
        self._emit_status("画折线：连续点击，双击/Enter/右键结束；Esc 取消，Backspace 撤点。", 8000)

    def _begin_draw_curve(self) -> None:
        """切换画曲线模式；再点一次退出。"""
        if self._annotations is None or not self._map_tools_enabled:
            return
        if self._annotations.mode is InteractionMode.DRAW_CURVE:
            self._canvas.set_annotation_mode(InteractionMode.VIEW)
            self._sync_rail_checked(InteractionMode.VIEW)
            self._emit_status("已退出画曲线。")
            return
        self._canvas.set_annotation_mode(InteractionMode.DRAW_CURVE)
        self._sync_rail_checked(InteractionMode.DRAW_CURVE)
        self._emit_status("画曲线：连续点击控制点，双击/Enter/右键结束；Esc 取消，Backspace 撤点。", 8000)

    def _begin_place_pin(self) -> None:
        """按符号库当前选项进入落点；再点已勾选的按钮则退出。"""
        if self._annotations is None or not self._map_tools_enabled:
            return
        if self._annotations.mode is InteractionMode.PLACE_PIN:
            self._canvas.set_annotation_mode(InteractionMode.VIEW)
            self._sync_rail_checked(InteractionMode.VIEW)
            self._emit_status("已退出落点标记。")
            return
        key = self._legend.selected_key() or "office"
        self._annotations.set_place_symbol(key)
        self._canvas.set_annotation_mode(InteractionMode.PLACE_PIN)
        self._sync_rail_checked(InteractionMode.PLACE_PIN)
        label = self._symbol_library.fallback(key).label
        self._emit_status(f"落点：{label} — 单击放置，Esc 退出，Delete 删除选中，可拖动。", 8000)

    def _on_palette_symbol_chosen(self, key: str) -> None:
        """单击符号：记下下次落点要用的符号；已选中图钉时改成这个符号。"""
        if self._annotations is None or not self._map_tools_enabled:
            return
        self._annotations.set_place_symbol(key)
        if self._annotations.restyle_selected_pin(key):
            self._emit_status(f"已把选中图钉改成 {self._symbol_library.fallback(key).label}。")

    def _rename_selected_pin(self, _annotation_id: str) -> None:
        """双击图钉后改名称。"""
        if self._annotations is None or not self._map_tools_enabled:
            return
        pin = self._annotations.document.find_pin(self._annotations.selected_id)
        if pin is None:
            return
        from PySide6.QtWidgets import QInputDialog

        text, ok = QInputDialog.getText(self, "标注名称", "显示在图钉下方的名称：", text=pin.label)
        if not ok:
            return
        self._annotations.rename_selected(text.strip() or pin.label)

    def _on_add_symbol_at_center(self, key: str) -> None:
        """符号库双击：落到视口中心。改已有图钉走单击，避免双击又改又加。"""
        if self._annotations is None or not self._map_tools_enabled:
            return
        self._annotations.add_pin(key)

    def _on_annotation_selection(self, annotation_id: str) -> None:
        """选中图钉时，符号库跟着显示它当前的符号，方便改。选中手绘线时打开线条样式按钮。"""
        self._refresh_line_style_button()
        if self._annotations is None or not annotation_id:
            return
        pin = self._annotations.document.find_pin(annotation_id)
        if pin is not None:
            self._legend.select_key(pin.symbol_key)

    def _refresh_line_style_button(self) -> None:
        """有手绘线被选中时，工具条上的「线条样式」才可点。"""
        enabled = (
            self._map_tools_enabled
            and self._annotations is not None
            and bool(self._canvas.selected_annotation_line_id())
        )
        self._style_button.setEnabled(enabled)

    def _edit_selected_line_style(self) -> None:
        """工具条改当前选中手绘线的样式。"""
        if not self._map_tools_enabled:
            return
        self._canvas.edit_selected_annotation_line()

    def _on_upload_symbol(self) -> None:
        """上传自定义图标到符号库。"""
        from PySide6.QtWidgets import QFileDialog, QInputDialog

        path, _filter = QFileDialog.getOpenFileName(
            self,
            "选择符号图片",
            "",
            "图片 (*.png *.jpg *.jpeg *.bmp *.webp)",
        )
        if not path:
            return
        label, ok = QInputDialog.getText(self, "符号名称", "显示在符号库里的名称：")
        if not ok or not label.strip():
            return
        try:
            symbol = self._symbol_library.add_custom(Path(path), label=label.strip())
        except ValueError as exc:
            QMessageBox.warning(self, "无法上传", str(exc))
            return
        from fx.features.map.presentation.drawing import LegendCell

        cells = list(self._session.legend_cells)
        if all(cell.kind != symbol.key for cell in cells):
            cells.append(LegendCell(symbol.key, symbol.label, "marker", color=symbol.color))
            self._session.replace_cells(cells)
        self._session.set_icon(symbol.key, symbol.image_path or "")
        self._legend.refresh()

    def _on_delete_custom_symbol(self, key: str) -> None:
        """删除符号库里的自定义符号。已经落在图上的点仍保留原来的 key。"""
        try:
            self._symbol_library.remove_custom(key)
        except Exception as exc:  # noqa: BLE001
            QMessageBox.warning(self, "无法删除", str(exc))
            return
        self._legend.refresh()

    def _seed_session_from_library(self) -> None:
        """打开地图时，把符号库里已有的自定义名称和图标写进会话，两页看到同一套。"""
        from fx.features.map.presentation.drawing import canonical_marker_kind

        for cell in self._session.legend_cells:
            if cell.role != "marker":
                continue
            kind = canonical_marker_kind(cell.kind)
            symbol = self._symbol_library.fallback(kind)
            if kind not in self._session.labels and symbol.label and symbol.label != cell.label:
                self._session.set_label(kind, symbol.label)
            if kind not in self._session.icons and symbol.image_path:
                self._session.set_icon(kind, symbol.image_path)

    def _sync_library_from_session(self) -> None:
        """图例改过的设施名称和图标写进符号库，地图上的图钉跟着变。"""
        changed = sync_library_from_session(self._session, self._symbol_library)
        self._canvas.set_line_style_overrides(self._session.line_styles)
        if changed:
            self._legend.refresh()
            invalidate = getattr(self._canvas, "invalidate_symbol_cache", None)
            if callable(invalidate):
                invalidate()
            else:
                self._canvas.update()

    def _on_legend_edit_line(self, style_key: str) -> None:
        """双击图例线条，改颜色和线宽。地图页和出图页用同一只对话框。"""
        from PySide6.QtWidgets import QDialog

        from fx.features.map.presentation.drawing import (
            LineStyle,
            default_line_styles,
        )
        from fx.features.map.presentation.widgets.line_style_dialog import LineStyleDialog

        defaults = default_line_styles(self._session.legend_cells)
        fallback = defaults.get(style_key, LineStyle(style_key, style_key, "#333333", 1.0))
        current = self._session.line_styles.get(style_key)
        style = LineStyle(
            style_key,
            fallback.label,
            current[0] if current is not None else fallback.color,
            current[1] if current is not None else fallback.width,
        )
        dialog = LineStyleDialog(self, style)
        if dialog.exec() != QDialog.DialogCode.Accepted:
            return
        color, width = dialog.values()
        self._session.set_line_style(style_key, color, width)

    def _legend_cell_for(self, kind: str):
        """按符号 key 取出图例格；自定义符号没有格子时临时拼一格给对话框用。"""
        from fx.features.map.presentation.drawing import (
            LegendCell,
            default_legend_label,
        )

        for cell in self._session.legend_cells:
            if cell.kind == kind:
                return cell
        label = default_legend_label(kind, self._session.legend_cells) or self._symbol_library.fallback(kind).label
        return LegendCell(kind, label, "marker")

    def _on_legend_edit_symbol(self, kind: str) -> None:
        """改设施或地名的显示名称和图标。图标可选，取消选图仍保存名称。"""
        from PySide6.QtWidgets import QDialog

        from fx.features.map.presentation.widgets.legend_edit_dialogs import LegendSymbolDialog

        cell = self._legend_cell_for(kind)
        current = self._session.display_label(cell)
        icon = self._session.icons.get(kind) or (self._symbol_library.fallback(kind).image_path or "")
        size_px = self._session.sizes.get(kind) or self._symbol_library.fallback(kind).size_px
        dialog = LegendSymbolDialog(self, cell, current, icon, size_px)
        if dialog.exec() != QDialog.DialogCode.Accepted:
            return
        label, path = dialog.values()
        self._session.set_label(kind, label)
        self._session.set_icon(kind, path)
        self._session.set_size(kind, dialog.size_px())

    def _on_legend_reset_symbol(self, kind: str) -> None:
        """恢复内置名称和图标，并清掉符号库里的覆盖。"""
        from fx.features.map.presentation.drawing import default_legend_label

        default = default_legend_label(kind, self._session.legend_cells) or self._symbol_library.fallback(kind).label
        self._session.set_label(kind, default)
        self._session.set_icon(kind, "")

    def _on_region_selected(self, selection: object) -> None:
        """框选完成，带着这块范围去预览。"""
        from fx.features.map.presentation.widgets.annotation_controller import SelectionRect

        if isinstance(selection, SelectionRect):
            self._export_with_viewport(selection.bounds, selection.corners)
            return
        if isinstance(selection, tuple) and len(selection) == 4:
            self._export_with_viewport(selection)

    def _export_with_viewport(
        self,
        viewport: tuple[float, float, float, float],
        corners: tuple[tuple[float, float], ...] | None = None,
    ) -> None:
        """框选完成后打开出图页。地图页保持打开，方便改标注后再切回去。"""
        if self._document is None or self._annotations is None:
            return
        docs = getattr(self._host, "document_area", None)
        if docs is None:
            self._emit_status("当前窗口无法打开出图页。", 6000)
            return
        docs.open_map_export_tab(self._node_id, viewport, corners)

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

    @property
    def _items_by_id(self):
        """项目对象 id → 树节点。测试沿用这个入口。"""
        return self._name_tree.items_by_id

    def _fill_tree(self, document: MapDocument) -> None:
        """把地图对象填进共用名称树。"""
        self._name_tree.set_folder_color(self._canvas.color_for_folder)
        self._name_tree.set_document(document)

    def _apply_filter(self, text: str) -> None:
        """按名称留下对象。"""
        self._name_tree.apply_filter(text)

    def _on_tree_feature_activated(self, feature_id: str) -> None:
        if self._syncing:
            return
        self._syncing = True
        try:
            self._canvas.select_feature(feature_id)
        finally:
            self._syncing = False

    def _on_tree_item_clicked(self, item, _column: int) -> None:  # noqa: ANN001
        """测试仍走这一处。真正的单击展开在名称树里。"""
        self._name_tree._on_item_clicked(item, _column)

    def _canvas_focus_feature(self, feature_id: str) -> None:
        """双击名称树上的对象，把视野移过去。"""
        self._canvas.focus_feature(feature_id)

    def _on_canvas_selected(self, feature_id: str) -> None:
        if self._syncing:
            return
        self._syncing = True
        try:
            if not feature_id:
                self._name_tree.clear_selection()
                return
            self._name_tree.select_feature(feature_id)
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

        可重复调用。解析线程还在扫大文件时请求中断，并给它几秒把当前字节扫完。
        出图线程由出图页自己停。
        """
        if self._prepare_destroy_done:
            return
        self._prepare_destroy_done = True
        self._disposed = True
        self._load_seq += 1

        worker = self._worker
        self._worker = None
        if worker is not None:
            if worker.isRunning() and not worker.wait(0):
                logger.debug("奥维地图解析仍在进行，关闭时请求中断: node_id={}", self._node_id)
            release_qthread(
                worker,
                wait_ms=5000,
                disconnect=(worker.finished_ok, worker.failed),
            )

        QCoreApplication.removePostedEvents(self)
