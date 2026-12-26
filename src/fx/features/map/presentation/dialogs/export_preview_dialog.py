"""出图页上的预览图面。

底图在后台画好。图名、说明、图例和边框是图面上的独立图层，改字或拖动不必重画底图。
保存时按右侧的输出尺寸出全图，拖过的位置会按比例带到成品上。
"""

from __future__ import annotations

from dataclasses import replace

from PySide6.QtCore import Qt, QTimer, Signal
from PySide6.QtGui import QFont, QImage
from PySide6.QtWidgets import (
    QCheckBox,
    QHBoxLayout,
    QLabel,
    QPushButton,
    QScrollArea,
    QSplitter,
    QVBoxLayout,
    QWidget,
)

from fx.features.map.drawing.tile_sources import TileSource
from fx.features.map.presentation.drawing import SheetFacts
from fx.features.map.presentation.dialogs.export_settings_dialog import MapExportSettings, MapExportSettingsPanel
from fx.features.map.presentation.export_prefs import (
    MapExportPreviewPrefs,
    load_map_export_preview_prefs,
    save_map_export_preview_prefs,
)
from fx.features.map.presentation.sheet_session import MapSheetSession
from fx.features.map.presentation.widgets.legend_panel import LegendPanel
from fx.features.map.presentation.widgets.map_name_tree import MapNameTree
from fx.features.map.presentation.widgets.sheet_preview_canvas import ExportPreviewCanvas

__all__ = [
    "PREVIEW_LONG_EDGE",
    "ExportPreviewCanvas",
    "MapExportPreviewDialog",
    "MapExportPreviewPane",
    "preview_pixel_size",
]

PREVIEW_LONG_EDGE = 960
"""旧预览长边。出图页现在按保存尺寸排版，这个值只留给仍按长边缩放的调用。"""

PREVIEW_MIN_EDGE = 64
"""渲染器拒绝更小的图。"""

_PREVIEW_DEBOUNCE_MS = 400
"""连续改选项时合并成一次重画。"""

_PREVIEW_ZOOM_STEP = 1.25
"""工具栏放大、缩小按钮每次的比例。"""


def preview_pixel_size(width: int, height: int, long_edge: int = PREVIEW_LONG_EDGE) -> tuple[int, int]:
    """
    把输出尺寸缩到预览长边以内，保持宽高比。

    已经不大于长边时原样返回，避免把小图放大变糊。
    """
    width = max(int(width), 1)
    height = max(int(height), 1)
    longest = max(width, height)
    if longest <= long_edge:
        return max(width, PREVIEW_MIN_EDGE), max(height, PREVIEW_MIN_EDGE)
    scale = long_edge / longest
    return (
        max(PREVIEW_MIN_EDGE, round(width * scale)),
        max(PREVIEW_MIN_EDGE, round(height * scale)),
    )


class MapExportPreviewPane(QWidget):
    """
    出图页的主体。

    打开后以及选项变化时发出 ``preview_requested``，由页签在后台画图再调 ``show_preview``。
    """

    preview_requested = Signal(object)
    """携带一份 :class:`MapExportSettings`，请按当前范围生成预览。"""

    save_requested = Signal()
    """用户点了保存到工作区。"""

    reselect_requested = Signal()
    """用户要回到地图页重新框选。"""

    def __init__(
        self,
        parent: QWidget | None = None,
        *,
        default_title: str = "",
        session: MapSheetSession | None = None,
        legend: LegendPanel | None = None,
    ) -> None:
        super().__init__(parent)
        self._preview_started = False
        self._map_signature: tuple[object, ...] | None = None
        self._session = session
        self._applying_session = False
        #: 已经为缺几何补拉过的周边层。同一层不再反复重画。
        self._missing_layer_refresh_keys: set[str] = set()

        root = QVBoxLayout(self)
        root.setContentsMargins(8, 8, 8, 8)
        hint = QLabel("预览可缩放、平移。具体操作见各控件的悬停提示。", self)
        hint.setWordWrap(True)
        hint.setProperty("secondary", True)
        hint.setToolTip(
            "滚轮缩放；拖空白处、中键拖、或按住空格再拖可平移；双击空白回到整图。"
            "线路、河流、地名的位置来自地图数据，不能拖离坐标，选中后可按 Delete 从图上删掉。"
            "左侧图层表同一行勾选画出和写名。右侧名称树只定位项目对象和设施。"
            "设施从图例拖到图上。线路名称默认在左侧，按住 Alt 再拖可挪开。"
        )
        root.addWidget(hint)

        splitter = QSplitter(Qt.Orientation.Horizontal, self)
        self._legend = legend if legend is not None else LegendPanel(splitter)
        if session is not None:
            from fx.features.map.presentation.drawing import default_symbol_library

            self._legend.bind(session, default_symbol_library())
        splitter.addWidget(self._legend)

        left = QWidget(splitter)
        left_layout = QVBoxLayout(left)
        left_layout.setContentsMargins(0, 0, 0, 0)
        self._canvas = ExportPreviewCanvas(left)
        self._canvas.bind_annotation_pins()
        self._canvas.setToolTip(
            "滚轮缩放；拖空白处、中键拖、或按住空格再拖可平移；双击空白回到整图。"
            "选中图名、说明、图例或手绘线后可拖动。Delete 删除选中项。"
            "线路名称默认在左侧，按住 Alt 再拖可挪开。"
        )
        left_layout.addWidget(self._canvas, 1)
        self._status = QLabel("正在生成预览…", left)
        self._status.setWordWrap(True)
        self._status.setProperty("secondary", True)
        left_layout.addWidget(self._status)

        right = QWidget(splitter)
        right_layout = QVBoxLayout(right)
        right_layout.setContentsMargins(0, 0, 0, 0)
        right_layout.setSpacing(6)
        self._name_tree = MapNameTree(right, locate=False)
        self._name_tree.setMinimumHeight(180)
        right_layout.addWidget(self._name_tree, 1)

        scroll = QScrollArea(right)
        scroll.setWidgetResizable(True)
        scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self._panel = MapExportSettingsPanel(
            scroll,
            default_title=default_title,
            default_note_heading="工程简要说明",
            show_scale_bar=False,
            initial_basemap_key="",
        )
        remembered = load_map_export_preview_prefs()
        if remembered is not None:
            self._panel.apply_prefs(remembered)
            self._canvas.apply_prefs(remembered)
        if session is not None:
            self._panel.bind_session(session)
            self._name_tree.bind(session)
            self._canvas.bind_session(session)
            self._apply_session_legend()
            self._canvas.set_name_visibility(session.name_visibility())
            session.legend_changed.connect(self._on_session_legend)
            session.visibility_changed.connect(self._on_session_visibility)
            session.name_visibility_changed.connect(self._on_session_name_visibility)
            self._panel._construction.clicked.connect(session.apply_construction_preset)
        scroll.setWidget(self._panel)
        scroll.setMinimumWidth(360)
        scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAsNeeded)
        right.setMinimumWidth(360)
        right_layout.addWidget(scroll, 1)
        splitter.addWidget(left)
        splitter.addWidget(right)
        splitter.setStretchFactor(0, 0)
        splitter.setStretchFactor(1, 3)
        splitter.setStretchFactor(2, 1)
        splitter.setSizes([300, 640, 380])
        root.addWidget(splitter, 1)

        buttons = QHBoxLayout()
        self._zoom_out_button = QPushButton("缩小", self)
        self._zoom_out_button.setAutoDefault(False)
        self._zoom_out_button.setToolTip("缩小预览（滚轮同样可以缩放）")
        self._zoom_out_button.clicked.connect(lambda: self._canvas.zoom_by(1 / _PREVIEW_ZOOM_STEP))
        buttons.addWidget(self._zoom_out_button)
        self._zoom_in_button = QPushButton("放大", self)
        self._zoom_in_button.setAutoDefault(False)
        self._zoom_in_button.setToolTip("放大预览（滚轮同样可以缩放）")
        self._zoom_in_button.clicked.connect(lambda: self._canvas.zoom_by(_PREVIEW_ZOOM_STEP))
        buttons.addWidget(self._zoom_in_button)
        self._fit_button = QPushButton("适合窗口", self)
        self._fit_button.setAutoDefault(False)
        self._fit_button.setToolTip("整张图放进窗口，之后随窗口尺寸重新贴合")
        self._fit_button.clicked.connect(self._canvas.fit_to_window)
        buttons.addWidget(self._fit_button)
        add_text = QPushButton("添加文字", self)
        add_text.setAutoDefault(False)
        add_text.setToolTip("在图上加一段文字，并可设置字体、字号、粗细和颜色。")
        add_text.clicked.connect(lambda: self._canvas.add_text())
        buttons.addWidget(add_text)
        self._style_button = QPushButton("线条样式", self)
        self._style_button.setAutoDefault(False)
        self._style_button.setEnabled(False)
        self._style_button.setToolTip("先点选一条手绘折线或曲线，再改颜色、线宽和长度标注。")
        self._style_button.clicked.connect(self._canvas.edit_selected_annotation_line)
        buttons.addWidget(self._style_button)
        self._canvas.annotation_line_selection_changed.connect(self._refresh_line_style_button)
        stack = self._canvas.undo.stack
        self._undo_action = stack.createUndoAction(self, "撤销")
        self._redo_action = stack.createRedoAction(self, "重做")
        undo_btn = QPushButton("撤销", self)
        undo_btn.setAutoDefault(False)
        undo_btn.setToolTip("撤销上一步编辑（Ctrl+Z）。拖动只在松开时记一笔。")
        undo_btn.setEnabled(False)
        redo_btn = QPushButton("重做", self)
        redo_btn.setAutoDefault(False)
        redo_btn.setToolTip("重做（Ctrl+Y）")
        redo_btn.setEnabled(False)
        stack.canUndoChanged.connect(undo_btn.setEnabled)
        stack.canRedoChanged.connect(redo_btn.setEnabled)
        undo_btn.clicked.connect(self._undo_action.trigger)
        redo_btn.clicked.connect(self._redo_action.trigger)
        self.addAction(self._undo_action)
        self.addAction(self._redo_action)
        buttons.addWidget(undo_btn)
        buttons.addWidget(redo_btn)
        self._lengths = QCheckBox("长度标注", self)
        self._lengths.setChecked(True if session is None else session.show_annotation_lengths)
        self._lengths.setToolTip("手绘折线旁边的里程。关掉后线还在，只是不写长度。")
        self._lengths.toggled.connect(self._on_lengths_toggled)
        if session is not None:
            session.lengths_changed.connect(self._sync_lengths_check)
        buttons.addWidget(self._lengths)
        buttons.addStretch(1)
        self._save = QPushButton("保存到工作区", self)
        self._save.setProperty("primary", True)
        self._save.setAutoDefault(False)
        self._save.setDefault(False)
        self._save.setEnabled(False)
        self._save.setToolTip("按右侧输出尺寸保存成品图到工作区。")
        self._save.clicked.connect(self.save_requested.emit)
        self._reselect = QPushButton("重新框选", self)
        self._reselect.setAutoDefault(False)
        self._reselect.setToolTip("回到地图页，重新拖出一块出图范围。")
        self._reselect.clicked.connect(self.reselect_requested.emit)
        buttons.addWidget(self._save)
        buttons.addWidget(self._reselect)
        root.addLayout(buttons)

        self._panel.changed.connect(self._on_panel_changed)
        self._canvas.edits_changed.connect(self._on_canvas_edits)
        self._timer = QTimer(self)
        self._timer.setSingleShot(True)
        self._timer.setInterval(_PREVIEW_DEBOUNCE_MS)
        self._timer.timeout.connect(self._emit_preview)

    @property
    def canvas(self) -> ExportPreviewCanvas:
        """图幅画布。出图页用它叠标注图钉。"""
        return self._canvas

    @property
    def legend(self) -> LegendPanel:
        """左侧图层表。画出和写名在同一行。"""
        return self._legend

    @property
    def name_tree(self) -> MapNameTree:
        """右侧名称树。列项目对象、设施和手绘线条，和地图页共用会话。"""
        return self._name_tree

    def set_name_tree_document(self, document, pins=None) -> None:  # noqa: ANN001
        """出图页拿到地图对象和图钉后，填进同一棵名称树。"""
        self._name_tree.set_document(document)
        self._name_tree.set_pins(pins)

    def set_name_tree_lines(self, lines) -> None:  # noqa: ANN001
        """出图页名称树同步手绘线。"""
        self._name_tree.set_lines(lines)

    def settings(self) -> MapExportSettings:
        """当前参数。拖过的位置、线条样式和自由文字一并带上。设施走标注，不再另存一份。"""
        if self._session is not None:
            self._panel.set_visibility(self._session.visible_line_keys, self._session.visible_place_keys)
        panel = self._panel.settings()
        edits = self._canvas.edits().scaled(panel.width)
        legend_cells = edits.legend_cells
        legend_icons = edits.icons
        legend_labels = edits.labels
        visible_lines = panel.visible_line_keys
        visible_places = panel.visible_place_keys
        if self._session is not None:
            legend_cells = self._session.encoded_cells()
            legend_icons = tuple(self._session.icons.items())
            legend_labels = tuple(self._session.labels.items())
            visible_lines = self._session.visible_line_keys
            visible_places = self._session.visible_place_keys
        return replace(
            panel,
            title_pos=self._canvas.anchor("title"),
            note_pos=self._canvas.anchor("note"),
            note_width=self._canvas.note_width_ratio(),
            legend_pos=self._canvas.anchor("legend"),
            north_arrow_pos=self._canvas.anchor("north"),
            line_styles=edits.line_styles,
            visible_line_keys=visible_lines,
            visible_place_keys=visible_places,
            placed_markers=(),
            legend_icons=legend_icons,
            legend_labels=legend_labels,
            line_label_pos=edits.line_label_pos,
            free_texts=edits.texts,
            legend_cells=legend_cells,
            hidden_feature_ids=edits.hidden_feature_ids,
            hidden_name_keys=(
                self._session.hidden_name_keys if self._session is not None else panel.hidden_name_keys
            ),
        )

    def format_suffix(self) -> str:
        """当前格式对应的文件后缀。"""
        return self._panel.format_suffix()

    def show_preview(
        self,
        payload: bytes,
        note: str,
        facts: SheetFacts | None = None,
        *,
        map_rotation: float = 0.0,
        basemap: TileSource | None = None,
        overlay: TileSource | None = None,
        baked_zoom: int = 0,
        allow_network: bool = True,
    ) -> None:
        """显示后台画好的底图，并把线路、地名做成可编辑对象。

        放大超过这张图烘进去的瓦片级别后，画布会另取更高一级的底图。
        """
        image = QImage()
        if not image.loadFromData(payload):
            self.show_preview_error("预览图片无法显示。")
            return
        self._apply_chrome()
        if self._session is not None:
            self._canvas.set_visible_line_keys(self._session.visible_line_keys)
            self._canvas.set_visible_place_keys(self._session.visible_place_keys)
            self._canvas.set_name_visibility(self._session.name_visibility())
        self._canvas.set_sheet(image, note, facts)
        self._canvas.set_basemap(
            basemap,
            overlay,
            baked_zoom=baked_zoom,
            allow_network=allow_network,
        )
        if self._session is not None:
            self._canvas.set_visible_line_keys(self._session.visible_line_keys)
            self._canvas.set_visible_place_keys(self._session.visible_place_keys)
        self._canvas.set_map_rotation(map_rotation)
        self._sync_library_from_legend()
        self._status.setText(note or "预览已更新。")
        self._save.setEnabled(True)

    def show_preview_error(self, message: str) -> None:
        """预览失败。仍允许保存，正式导出会再走一遍并给出结果。"""
        self._canvas.set_note(message)
        self._status.setText(message)
        self._save.setEnabled(True)

    def show_progress(self, message: str) -> None:
        """后台还在取底图或周边要素时，把这一步写在预览下方。"""
        self._status.setText(message)
        if not self._canvas.has_image():
            self._canvas.set_note(message)

    def start_preview(self) -> None:
        """页签显示后请求第一张预览。"""
        if self._preview_started:
            return
        self._preview_started = True
        self._emit_preview()

    def showEvent(self, event) -> None:  # type: ignore[override]
        super().showEvent(event)
        self.start_preview()

    def persist_prefs(self) -> None:
        """把表单、线条样式、图标和文字样式记下来。"""
        self._persist_prefs()

    def _refresh_line_style_button(self) -> None:
        """有手绘线被选中时，「线条样式」才可点。"""
        self._style_button.setEnabled(self._canvas.selected_annotation_line() is not None)

    def _on_session_legend(self) -> None:
        if self._applying_session or self._canvas._applying_session:
            return
        self._applying_session = True
        try:
            self._apply_session_legend()
            self._persist_prefs()
        finally:
            self._applying_session = False

    def _on_session_visibility(self) -> None:
        if self._session is None:
            return
        self._canvas.set_visible_line_keys(self._session.visible_line_keys)
        self._canvas.set_visible_place_keys(self._session.visible_place_keys)
        self._apply_chrome()
        self._persist_prefs()
        if self._refresh_missing_visible_layers():
            return
        signature = self._map_signature_of(self.settings())
        if signature == self._map_signature and self._canvas.has_image():
            return
        self._schedule_preview()

    def _refresh_missing_visible_layers(self) -> bool:
        """
        勾上的周边层在当前事实里没有几何时，补拉一次并重画。

        首次预览若没取全，只切换显隐不会把国道补出来。同一层补过仍没有，
        就当作这一带确实没有这类线，避免反复重画。
        """
        facts = self._canvas.sheet_facts()
        if facts is None or self._session is None:
            return False
        present = {line.key for line in facts.lines}
        surrounding = {
            "highway",
            "national",
            "provincial",
            "arterial",
            "county",
            "track",
            "road",
            "river",
            "stream",
            "railway",
        }
        missing = {
            key
            for key in self._session.visible_line_keys
            if key in surrounding and key not in present
        }
        pending = missing - self._missing_layer_refresh_keys
        recovered = {
            key
            for key in self._missing_layer_refresh_keys
            if key in present
        }
        if recovered:
            self._missing_layer_refresh_keys.difference_update(recovered)
        if not pending:
            return False
        self._missing_layer_refresh_keys.update(pending)
        self._schedule_preview()
        return True

    def _on_lengths_toggled(self, checked: bool) -> None:
        """总开关手绘线旁边的里程。预览线是独立对象，不必重画底图。"""
        if self._session is not None:
            self._session.set_show_annotation_lengths(checked)
        self._canvas.set_show_annotation_lengths(checked)
        self._persist_prefs()

    def _sync_lengths_check(self) -> None:
        """地图页改了长度开关时，出图页勾选跟着变。"""
        if self._session is None:
            return
        checked = self._session.show_annotation_lengths
        if self._lengths.isChecked() != checked:
            self._lengths.blockSignals(True)
            self._lengths.setChecked(checked)
            self._lengths.blockSignals(False)
        self._canvas.set_show_annotation_lengths(checked)

    def _on_session_name_visibility(self) -> None:
        """名称勾选只改字，不重画底图。保存时再按同一份隐藏键出成品。"""
        if self._session is None:
            return
        self._canvas.set_name_visibility(self._session.name_visibility())
        self._persist_prefs()

    def _apply_session_legend(self) -> None:
        if self._session is None:
            return
        self._canvas.apply_session()

    def _on_canvas_edits(self) -> None:
        """图例或排版改了之后，写回共用会话，并把设施符号同步回符号库。"""
        if self._session is not None and not self._applying_session:
            self._push_canvas_legend_to_session()
        self._sync_library_from_legend()
        self._persist_prefs()

    def _push_canvas_legend_to_session(self) -> None:
        """图幅上改过的图例写回会话。真正的写入在画布里，这里只补一次排版变更。"""
        self._canvas.commit_session_legend()

    def _sync_library_from_legend(self) -> None:
        """图例里的项目部、材料站、班组与符号库共用同一套 key。"""
        from fx.features.map.presentation.drawing import default_symbol_library
        from fx.features.map.presentation.legend_sync import sync_library_from_session
        from fx.features.map.presentation.sheet_session import MapSheetSession

        library = default_symbol_library()
        if self._session is not None:
            sync_library_from_session(self._session, library)
            return
        # 没有会话的测试页，仍按画布上的图例改符号库。
        scratch = MapSheetSession("preview-scratch", load_prefs=False)
        scratch.legend_cells = list(self._canvas.legend_cells())
        edits = self._canvas.edits()
        scratch.labels = {kind: label for kind, label in edits.labels}
        scratch.icons = {kind: path for kind, path in edits.icons}
        sync_library_from_session(scratch, library)
        scratch.deleteLater()

    def _persist_prefs(self) -> None:
        """把表单、线条样式、图标和文字样式记下来。不记这一张图上摆的设施。"""
        panel = self._panel.settings()
        edits = self._canvas.edits()
        basemap_key = panel.basemap.key if panel.basemap is not None else ""
        overlay_key = panel.overlay.key if panel.overlay is not None else ""
        visible_lines = panel.visible_line_keys
        visible_places = panel.visible_place_keys
        legend_cells = edits.legend_cells
        legend_icons = edits.icons
        legend_labels = edits.labels
        line_styles = edits.line_styles
        if self._session is not None:
            visible_lines = self._session.visible_line_keys
            visible_places = self._session.visible_place_keys
            legend_cells = self._session.encoded_cells()
            legend_icons = tuple(self._session.icons.items())
            legend_labels = tuple(self._session.labels.items())
            line_styles = tuple(
                (key, color, width) for key, (color, width) in self._session.line_styles.items()
            )
        save_map_export_preview_prefs(
            MapExportPreviewPrefs(
                width=panel.width,
                height=panel.height,
                basemap_key=basemap_key,
                overlay_key=overlay_key,
                image_format=panel.image_format.value,
                include_context=panel.include_context,
                show_labels=panel.show_labels,
                hidden_name_keys=(
                    self._session.hidden_name_keys if self._session is not None else panel.hidden_name_keys
                ),
                name_visibility_rev=2,
                show_annotation_lengths=(
                    True if self._session is None else self._session.show_annotation_lengths
                ),
                show_legend=panel.show_legend,
                note_heading=panel.note_heading,
                note_body=panel.note_body,
                note_heading_px=panel.note_heading_px,
                note_body_px=panel.note_body_px,
                sheet_inset=panel.sheet_inset,
                road_source=panel.road_source,
                offline_data=str(panel.offline_data) if panel.offline_data else "",
                allow_network=panel.allow_network,
                visible_line_keys=visible_lines,
                visible_place_keys=visible_places,
                north_arrow_pos=self._canvas.anchor("north"),
                preview_view=self._canvas.view_state(),
                line_styles=line_styles,
                legend_icons=legend_icons,
                legend_sizes=tuple(self._session.sizes.items()) if self._session is not None else (),
                legend_labels=legend_labels,
                legend_cells=legend_cells,
                text_style=self._canvas.text_style,
                reference_width=edits.reference_width,
            )
        )

    def _on_panel_changed(self) -> None:
        """改图名和说明只动图层。底图、范围、标注开关变了才重画。"""
        self._persist_prefs()
        self._apply_chrome()
        signature = self._map_signature_of(self._panel.settings())
        if signature == self._map_signature and self._canvas.has_image():
            return
        self._schedule_preview()

    def _apply_chrome(self) -> None:
        settings = self.settings()
        self._canvas.apply_chrome(
            title=settings.title,
            note_heading=settings.note_heading,
            note_body=settings.note_body,
            show_legend=settings.show_legend,
            note_heading_px=settings.note_heading_px,
            note_body_px=settings.note_body_px,
            sheet_inset=settings.sheet_inset,
        )
        self._canvas.set_visible_line_keys(settings.visible_line_keys)
        self._canvas.set_visible_place_keys(settings.visible_place_keys)
        lengths = True if self._session is None else self._session.show_annotation_lengths
        self._canvas.set_show_annotation_lengths(lengths)
        if self._lengths.isChecked() != lengths:
            self._lengths.blockSignals(True)
            self._lengths.setChecked(lengths)
            self._lengths.blockSignals(False)
        keys = settings.visible_line_keys
        if keys and "route" not in keys and "kv" not in keys:
            self._status.setText("线路路径已隐藏")
        elif self._status.text() == "线路路径已隐藏":
            self._status.setText("预览已更新。")

    def _map_signature_of(self, settings: MapExportSettings) -> tuple[object, ...]:
        """会影响底图内容的选项。图名、说明、图例开关不在里面。"""
        basemap = settings.basemap.key if settings.basemap is not None else ""
        overlay = settings.overlay.key if settings.overlay is not None else ""
        offline = str(settings.offline_data) if settings.offline_data else ""
        return (
            settings.width,
            settings.height,
            basemap,
            overlay,
            settings.include_context,
            settings.show_scale_bar,
            settings.allow_network,
            offline,
            settings.fetch_surroundings,
            settings.road_source,
        )

    def _schedule_preview(self) -> None:
        self._save.setEnabled(False)
        self._status.setText("正在生成预览…")
        self._canvas.set_note("正在生成预览…")
        self._timer.start()

    def _emit_preview(self) -> None:
        settings = self.settings()
        self._map_signature = self._map_signature_of(settings)
        self._save.setEnabled(False)
        self._status.setText("正在生成预览…")
        self.preview_requested.emit(settings)


# 旧测试和导入路径还可能用这个名字。出图已经改成页签，不再弹窗。
MapExportPreviewDialog = MapExportPreviewPane
