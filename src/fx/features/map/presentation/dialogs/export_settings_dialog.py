"""导出「地图环境渲染图」的参数对话框。

用户在文件树上右键一份 ``.ovkml`` / ``.kml`` / ``.ovobj``，选择导出渲染图，
这里让他决定三件事：

1. **画多大** —— 常用尺寸预设，或直接填宽高。
2. **叠什么** —— 底图来源、是否叠中文注记、是否要周边河流/道路/村庄。
3. **出什么格式** —— PNG 或 JPEG。

范围不在这里选：默认取「这份地图的全部要素」外扩一圈。用户要的正是
"这条线路附近有什么"，而不是让他自己框一个框。
"""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path

from PySide6.QtCore import Signal
from PySide6.QtWidgets import (
    QCheckBox,
    QComboBox,
    QDialog,
    QDialogButtonBox,
    QFileDialog,
    QFormLayout,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QPlainTextEdit,
    QPushButton,
    QSpinBox,
    QVBoxLayout,
    QWidget,
)

from fx.features.map.application.api import ExportOptions, ImageFormat
from fx.features.map.presentation.drawing import (
    PlacedText,
    construction_visible_line_keys,
    construction_visible_place_keys,
)
from fx.features.map.presentation.export_prefs import MapExportPreviewPrefs
from fx.features.map.drawing.tile_sources import (
    AMAP_LABELS,
    AMAP_SATELLITE,
    ESRI_WORLD_IMAGERY,
    OPENSTREETMAP,
    OPENTOPOMAP,
    TIANDITU_IMAGERY,
    TIANDITU_IMAGERY_LABELS,
    TIANDITU_VECTOR,
    TIANDITU_VECTOR_LABELS,
    TileSource,
    paired_basemap,
    paired_label_overlay,
    tianditu_token,
)

__all__ = ["MapExportSettings", "MapExportSettingsDialog", "MapExportSettingsPanel"]

#: 常用尺寸预设：``(显示名, 宽, 高)``。3:4 与 4:3 都是报告里常见的插图比例。
_SIZE_PRESETS: tuple[tuple[str, int, int], ...] = (
    ("1600 × 1200（4:3，报告插图）", 1600, 1200),
    ("2000 × 1500（4:3，打印）", 2000, 1500),
    ("2400 × 1600（3:2，宽幅）", 2400, 1600),
    ("1200 × 1600（3:4，竖排）", 1200, 1600),
    ("1024 × 768（网页）", 1024, 768),
)
_CUSTOM_INDEX = -1

#: 可选底图：``(显示名, 数据源)``。``None`` 表示不铺底图。
_BASEMAPS: tuple[tuple[str, TileSource | None], ...] = (
    ("卫星影像（Esri）", ESRI_WORLD_IMAGERY),
    ("天地图矢量", TIANDITU_VECTOR),
    ("天地图影像", TIANDITU_IMAGERY),
    ("地形图 + 村名（OpenTopoMap）", OPENTOPOMAP),
    ("路网图（OpenStreetMap）", OPENSTREETMAP),
    ("卫星影像（高德）", AMAP_SATELLITE),
    ("不铺底图（只在底色上画要素）", None),
)

#: 可叠加的注记层。天地图和影像底图的路名、村名都在单独一层。
_OVERLAYS: tuple[tuple[str, TileSource | None], ...] = (
    ("不叠加", None),
    ("中文注记（高德，含村名与路名）", AMAP_LABELS),
    ("中文注记（天地图矢量）", TIANDITU_VECTOR_LABELS),
    ("中文注记（天地图影像）", TIANDITU_IMAGERY_LABELS),
)

_MIN_SIZE = 400
_MAX_SIZE = 6000


@dataclass(frozen=True, slots=True)
class MapExportSettings:
    """对话框的取值结果。只存数据，不含 Qt 对象，便于测试与跨线程传递。"""

    width: int
    height: int
    image_format: ImageFormat
    basemap: TileSource | None
    overlay: TileSource | None
    include_context: bool
    show_labels: bool
    show_legend: bool
    show_scale_bar: bool
    title: str
    note_heading: str = ""
    """左下角说明的小标题。空串表示不写。"""

    note_body: str = ""
    """左下角说明正文。空串表示不写。"""

    note_heading_px: int = 0
    """说明小标题字号。0 表示按图宽自动。"""

    note_body_px: int = 0
    """说明正文字号。0 表示按图宽自动。"""

    title_pos: tuple[float, float] | None = None
    """图名左上角，相对图宽高的比例。没拖过时为空，保存时用默认位置。"""

    note_pos: tuple[float, float] | None = None
    """说明左上角，相对图宽高的比例。"""

    note_width: float = 0.0
    """说明框宽度，相对图宽的比例。0 表示按文字自动收窄。"""

    legend_pos: tuple[float, float] | None = None
    """图例左上角，相对图宽高的比例。"""

    north_arrow_pos: tuple[float, float] | None = None
    """指北针中心相对图宽高的比例。没拖过时为空。"""

    visible_line_keys: tuple[str, ...] = ()
    """要画的线条种类。空列表表示一项都不画。"""

    visible_place_keys: tuple[str, ...] = ()
    """要画的地名级别。空列表表示一级都不画。"""

    line_styles: tuple[tuple[str, str, float], ...] = ()
    """用户改过的线条样式，``(key, 颜色, 线宽)``。线宽已经按输出图宽换算。"""

    placed_markers: tuple[tuple[str, float, float], ...] = ()
    """用户拖上图的设施，``(符号名, 经度, 纬度)``。"""

    legend_icons: tuple[tuple[str, str], ...] = ()
    """非线条图例的自定义图标，``(符号名, 图片路径)``。"""

    legend_labels: tuple[tuple[str, str], ...] = ()
    """非线条图例的自定义名称，``(符号名, 显示名)``。"""

    line_label_pos: tuple[tuple[str, str, float, float], ...] = ()
    """用户拖过的线路名称，``(样式键, 文字, 经度, 纬度)``。"""

    free_texts: tuple[PlacedText, ...] = ()
    """用户添加的文字。"""

    legend_cells: tuple[tuple[str, str, str, str, str, float], ...] = ()
    """当前图例表。空表示内置模板。"""

    hidden_feature_ids: tuple[str, ...] = ()
    """预览里删掉的线路/地名身份。"""

    hidden_name_keys: tuple[str, ...] = ()
    """关掉的名称键。对象显隐仍看 ``visible_line_keys`` / ``visible_place_keys``。"""

    jpeg_quality: int = 92
    offline_data: Path | None = None
    """本地 OSM 数据文件。给了它就优先用本地数据，不依赖 Overpass。"""

    allow_network: bool = True
    """是否允许联网查 Overpass。工地现场应关掉。"""

    sheet_inset: float = 28.0
    """说明框和图例离图边的内边距。两个框共用。"""

    road_source: str = "osm"
    """高速、国道、省道来源：``osm`` 或 ``tianditu``。"""

    @property
    def fetch_surroundings(self) -> bool:
        """是否需要取周边要素。图层表勾了周边线或地名时就要取，不受旧开关影响。"""
        # 空列表在渲染器里表示全部显示，周边也要取。
        if not self.visible_line_keys and not self.visible_place_keys:
            return bool(self.include_context)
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
        if any(key in surrounding for key in self.visible_line_keys):
            return True
        return bool(self.visible_place_keys)

    def to_options(self) -> ExportOptions:
        """转成渲染器用的不可变选项。"""
        return ExportOptions(
            width=self.width,
            height=self.height,
            image_format=self.image_format,
            basemap=self.basemap,
            overlay=self.overlay,
            draw_project_features=True,
            draw_feature_labels=True,
            show_legend=self.show_legend,
            show_scale_bar=self.show_scale_bar,
            visible_line_keys=self.visible_line_keys,
            visible_place_keys=self.visible_place_keys,
            hidden_name_keys=self.hidden_name_keys,
            title=self.title,
            note_heading=self.note_heading,
            note_body=self.note_body,
            note_heading_px=self.note_heading_px,
            note_body_px=self.note_body_px,
            title_pos=self.title_pos,
            note_pos=self.note_pos,
            note_width=self.note_width,
            legend_pos=self.legend_pos,
            north_arrow_pos=self.north_arrow_pos,
            line_styles=self.line_styles,
            placed_markers=self.placed_markers,
            legend_icons=self.legend_icons,
            legend_labels=self.legend_labels,
            line_label_pos=self.line_label_pos,
            free_texts=self.free_texts,
            legend_cells=self.legend_cells,
            hidden_feature_ids=self.hidden_feature_ids,
            jpeg_quality=self.jpeg_quality,
            allow_network=self.allow_network,
            sheet_inset=self.sheet_inset,
            road_source=self.road_source,
        )


class MapExportSettingsPanel(QWidget):
    """导出参数表单。树右键对话框和框选预览共用这一份，避免两处选项不一致。"""

    changed = Signal()
    """会影响成图的选项变了。图片格式不发这个信号，它不改变画面内容。"""

    def __init__(
        self,
        parent: QWidget | None = None,
        *,
        default_title: str = "",
        default_note_heading: str = "",
        show_scale_bar: bool = True,
        initial_basemap_key: str | None = None,
    ) -> None:
        super().__init__(parent)
        self._include_scale_bar = show_scale_bar
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)

        form = QFormLayout()
        form.setRowWrapPolicy(QFormLayout.RowWrapPolicy.WrapLongRows)
        form.setFieldGrowthPolicy(QFormLayout.FieldGrowthPolicy.ExpandingFieldsGrow)

        self._size = QComboBox(self)
        for label, _width, _height in _SIZE_PRESETS:
            self._size.addItem(label)
        self._size.addItem("自定义")
        self._size.setCurrentIndex(0)
        form.addRow("输出尺寸", self._size)

        size_row = QHBoxLayout()
        self._width = QSpinBox(self)
        self._width.setRange(_MIN_SIZE, _MAX_SIZE)
        self._width.setSingleStep(100)
        self._width.setSuffix(" 像素")
        self._width.setValue(_SIZE_PRESETS[0][1])
        self._height = QSpinBox(self)
        self._height.setRange(_MIN_SIZE, _MAX_SIZE)
        self._height.setSingleStep(100)
        self._height.setSuffix(" 像素")
        self._height.setValue(_SIZE_PRESETS[0][2])
        size_row.addWidget(self._width)
        size_row.addWidget(QLabel("×", self))
        size_row.addWidget(self._height)
        size_row.addStretch(1)
        form.addRow("宽 × 高", size_row)

        self._basemap = QComboBox(self)
        for label, _source in _BASEMAPS:
            self._basemap.addItem(label)
        form.addRow("底图", self._basemap)

        self._overlay = QComboBox(self)
        for label, _source in _OVERLAYS:
            self._overlay.addItem(label)
        form.addRow("叠加注记", self._overlay)

        self._format = QComboBox(self)
        self._format.addItem("PNG（无损，适合插图）", ImageFormat.PNG)
        self._format.addItem("JPEG（体积小，适合邮件）", ImageFormat.JPEG)
        form.addRow("图片格式", self._format)

        self._title = QComboBox(self)
        self._title.setEditable(True)
        if default_title:
            self._title.addItem(default_title)
            self._title.setCurrentText(default_title)
        form.addRow("图名", self._title)

        self._note_heading = QLineEdit(self)
        self._note_heading.setPlaceholderText("例如：工程简要说明")
        if default_note_heading:
            self._note_heading.setText(default_note_heading)
        form.addRow("说明小标题", self._note_heading)

        self._note_body = QPlainTextEdit(self)
        self._note_body.setPlaceholderText("写在图面左下角，可换行")
        self._note_body.setFixedHeight(88)
        form.addRow("说明文字", self._note_body)

        self._note_heading_px = QSpinBox(self)
        self._note_heading_px.setRange(10, 36)
        self._note_heading_px.setValue(18)
        self._note_heading_px.setSuffix(" px")
        form.addRow("说明标题字号", self._note_heading_px)
        self._note_body_px = QSpinBox(self)
        self._note_body_px.setRange(8, 28)
        self._note_body_px.setValue(13)
        self._note_body_px.setSuffix(" px")
        form.addRow("说明正文字号", self._note_body_px)

        self._sheet_inset = QSpinBox(self)
        self._sheet_inset.setRange(8, 80)
        self._sheet_inset.setValue(28)
        self._sheet_inset.setSuffix(" px")
        self._sheet_inset.setToolTip("说明框和图例离图边的距离。改这一项，两个框一起动。")
        form.addRow("图边内边距", self._sheet_inset)

        self._road_source = QComboBox(self)
        self._road_source.addItem("OpenStreetMap", "osm")
        self._road_source.addItem("天地图", "tianditu")
        self._road_source.setToolTip(
            "高速、国道、省道用哪一套数据。天地图是 1:100 万公路，比 OSM 稀，但和天地图底图一致。"
            "河流、村庄仍用原来的周边数据。"
        )
        form.addRow("道路数据", self._road_source)

        layout.addLayout(form)

        self._context = QCheckBox("叠加周边河流、道路、村庄", self)
        self._context.setChecked(True)
        self._context.setVisible(False)
        layout.addWidget(self._context)
        surround_hint = QLabel(
            "周边河流、道路、村庄是否画出、是否写名，都在左侧图层表同一行勾选。河流分「河流」「溪流」两级。",
            self,
        )
        surround_hint.setWordWrap(True)
        surround_hint.setProperty("secondary", True)
        layout.addWidget(surround_hint)

        offline_row = QHBoxLayout()
        offline_row.setSpacing(6)
        self._offline_edit = QLineEdit(self)
        self._offline_edit.setPlaceholderText("可选：选择本地 OSM 数据（.geojson），断网也能出图")
        self._offline_edit.setReadOnly(True)
        self._offline_browse = QPushButton("选择…", self)
        self._offline_browse.clicked.connect(self._browse_offline_data)
        self._offline_clear = QPushButton("清除", self)
        self._offline_clear.clicked.connect(self._clear_offline_data)
        offline_row.addWidget(QLabel("本地数据", self))
        offline_row.addWidget(self._offline_edit, 1)
        offline_row.addWidget(self._offline_browse)
        offline_row.addWidget(self._offline_clear)
        layout.addLayout(offline_row)

        self._no_network = QCheckBox("完全离线（不联网，只用缓存与本地数据）", self)
        self._no_network.setToolTip(
            "工地现场勾选此项：不再尝试公共 Overpass 服务，避免长时间等待超时。"
        )
        layout.addWidget(self._no_network)

        self._legend = QCheckBox("显示图例", self)
        self._legend.setChecked(True)
        layout.addWidget(self._legend)

        self._scale = QCheckBox("显示比例尺", self)
        self._scale.setChecked(show_scale_bar)
        self._scale.setVisible(show_scale_bar)
        if show_scale_bar:
            layout.addWidget(self._scale)
        if initial_basemap_key is not None:
            self._select_combo(self._basemap, _BASEMAPS, initial_basemap_key)

        self._construction = QPushButton("施工平面图预设", self)
        self._construction.setToolTip(
            "白底、高等级道路和主干河流、市县与主要乡镇。县道、土路、溪流和社区村庄先关掉，仍可再勾选。"
        )
        self._construction.clicked.connect(self._apply_construction_preset)
        layout.addWidget(self._construction)

        self._visible_line_keys = construction_visible_line_keys()
        self._visible_place_keys = construction_visible_place_keys()
        self._hidden_name_keys: tuple[str, ...] = ()
        self._session = None

        self._offline_note = QLabel("", self)
        self._offline_note.setProperty("secondary", True)
        self._offline_note.setWordWrap(True)
        layout.addWidget(self._offline_note)

        self._size.currentIndexChanged.connect(self._on_preset_changed)
        self._basemap.currentIndexChanged.connect(self._on_basemap_changed)
        self._context.toggled.connect(self._refresh_note)
        self._no_network.toggled.connect(self._refresh_note)
        self._refresh_note()
        self._wire_preview_changes()

    def _wire_preview_changes(self) -> None:
        """把会改变画面的控件接到 ``changed``。格式只影响保存编码，不重画预览。"""
        self._size.currentIndexChanged.connect(self._emit_changed)
        self._width.valueChanged.connect(self._emit_changed)
        self._height.valueChanged.connect(self._emit_changed)
        self._overlay.currentIndexChanged.connect(self._on_overlay_changed)
        self._title.currentTextChanged.connect(self._emit_changed)
        self._note_heading.textChanged.connect(self._emit_changed)
        self._note_body.textChanged.connect(self._emit_changed)
        self._note_heading_px.valueChanged.connect(self._emit_changed)
        self._note_body_px.valueChanged.connect(self._emit_changed)
        self._sheet_inset.valueChanged.connect(self._emit_changed)
        self._road_source.currentIndexChanged.connect(self._emit_changed)
        self._context.toggled.connect(self._emit_changed)
        self._offline_edit.textChanged.connect(self._emit_changed)
        self._no_network.toggled.connect(self._emit_changed)
        self._legend.toggled.connect(self._emit_changed)
        self._scale.toggled.connect(self._emit_changed)

    def _emit_changed(self, *_args: object) -> None:
        self.changed.emit()

    def _browse_offline_data(self) -> None:
        """选择本地 OSM 数据文件。"""
        path, _selected = QFileDialog.getOpenFileName(
            self,
            "选择本地 OSM 数据",
            "",
            "OSM 数据 (*.geojson *.json *.osm)",
        )
        if not path:
            return
        self._offline_edit.setText(path)
        self._refresh_note()

    def _clear_offline_data(self) -> None:
        """清掉已选的本地数据，回到用缓存/联网。"""
        self._offline_edit.clear()
        self._refresh_note()

    def _on_preset_changed(self, index: int) -> None:
        """选了预设就同步宽高；选"自定义"则保留当前值让用户改。"""
        if index == _CUSTOM_INDEX or index >= len(_SIZE_PRESETS):
            return
        _label, width, height = _SIZE_PRESETS[index]
        self._width.setValue(width)
        self._height.setValue(height)

    def _refresh_note(self) -> None:
        """
        给一句实话，说明这次导出会连什么网。

        用户最怕的是"点了开始导出然后干等两分钟不知道在干什么"。
        """
        offline_path = self._offline_edit.text().strip()
        no_network = self._no_network.isChecked()
        wants_context = self._context.isChecked()
        wants_tiles = self._resolved_basemap() is not None

        if no_network:
            parts: list[str] = []
            if offline_path:
                parts.append("本地 OSM 数据里的周边要素")
            elif wants_context:
                parts.append("（没有本地数据，周边要素将缺失）")
            if wants_tiles:
                parts.append("磁盘缓存的底图瓦片")
            summary = "、".join(item for item in parts if item) or "只画本项目要素"
            self._offline_note.setText(f"完全离线：使用{summary}。未缓存的底图会留白。")
            return

        if not (wants_tiles or wants_context):
            self._offline_note.setText("当前设置不联网：只画本项目要素。")
            return

        parts = []
        if wants_tiles:
            parts.append("底图瓦片")
        if wants_context:
            parts.append("本地 OSM 数据的周边要素" if offline_path else "在线周边要素（可能较慢）")
        note = f"将获取{'与'.join(parts)}。失败时自动跳过，仍然出图。"
        basemap = self._resolved_basemap()
        if basemap is not None and basemap.needs_token() and not tianditu_token():
            note = "天地图需要本机配置 TIANDITU_TK。当前未配置，底图会留白。"
        self._offline_note.setText(note)

    def _current_basemap(self) -> TileSource | None:
        index = self._basemap.currentIndex()
        if 0 <= index < len(_BASEMAPS):
            return _BASEMAPS[index][1]
        return None

    def _current_overlay(self) -> TileSource | None:
        index = self._overlay.currentIndex()
        if 0 <= index < len(_OVERLAYS):
            return _OVERLAYS[index][1]
        return None

    def _resolved_basemap(self) -> TileSource | None:
        """白底却选了天地图注记时，补上对应底图，否则注记层是透明的。"""
        basemap = self._current_basemap()
        if basemap is not None:
            return basemap
        return paired_basemap(self._current_overlay())

    def _on_basemap_changed(self, *_args: object) -> None:
        """换底图时带上对应注记，并重画预览。"""
        self._pair_tianditu_overlay()
        self._refresh_note()
        self._emit_changed()

    def _on_overlay_changed(self, *_args: object) -> None:
        """只改注记时，如果底图还是白底，就把对应的天地图底图补上。"""
        needed = paired_basemap(self._current_overlay())
        if needed is not None and self._current_basemap() is None:
            self._basemap.blockSignals(True)
            try:
                self._select_combo(self._basemap, _BASEMAPS, needed.key)
            finally:
                self._basemap.blockSignals(False)
        self._refresh_note()
        self._emit_changed()

    def _pair_tianditu_overlay(self) -> None:
        """天地图矢量配矢量注记，影像配影像注记；离开天地图时撤掉这两层。"""
        paired = paired_label_overlay(self._current_basemap())
        current = self._current_overlay()
        self._overlay.blockSignals(True)
        try:
            if paired is not None:
                self._select_combo(self._overlay, _OVERLAYS, paired.key)
            elif current is not None and current.key.startswith("tianditu-"):
                self._select_combo(self._overlay, _OVERLAYS, "")
        finally:
            self._overlay.blockSignals(False)

    def settings(self) -> MapExportSettings:
        """读取当前取值。"""
        image_format = self._format.currentData()
        offline_text = self._offline_edit.text().strip()
        return MapExportSettings(
            width=self._width.value(),
            height=self._height.value(),
            image_format=image_format if isinstance(image_format, ImageFormat) else ImageFormat.PNG,
            basemap=self._resolved_basemap(),
            overlay=self._current_overlay(),
            include_context=self._context.isChecked(),
            show_labels=self._show_labels(),
            show_legend=self._legend.isChecked(),
            show_scale_bar=self._scale.isChecked() if self._include_scale_bar else False,
            visible_line_keys=self._current_line_keys(),
            visible_place_keys=self._current_place_keys(),
            hidden_name_keys=self._current_name_keys(),
            title=self._title.currentText().strip(),
            note_heading=self._note_heading.text().strip(),
            note_body=self._note_body.toPlainText().strip(),
            note_heading_px=int(self._note_heading_px.value()),
            note_body_px=int(self._note_body_px.value()),
            offline_data=Path(offline_text) if offline_text else None,
            allow_network=not self._no_network.isChecked(),
            sheet_inset=float(self._sheet_inset.value()),
            road_source=str(self._road_source.currentData() or "osm"),
        )

    def set_sheet_inset(self, inset: int) -> None:
        """测试和恢复配置时写入统一内边距。"""
        self._sheet_inset.setValue(int(inset))

    def set_road_source(self, source: str) -> None:
        """测试和恢复配置时切换道路来源。"""
        key = "tianditu" if str(source).strip().lower() == "tianditu" else "osm"
        index = self._road_source.findData(key)
        if index >= 0:
            self._road_source.setCurrentIndex(index)

    def bind_session(self, session) -> None:  # noqa: ANN001
        """出图页把共用会话交给设置栏。显隐和名称都以会话为准，这里不再另存一份。"""
        self._session = session
        self.set_visibility(session.visible_line_keys, session.visible_place_keys)
        self._hidden_name_keys = tuple(session.hidden_name_keys)

    def set_visibility(
        self,
        line_keys: tuple[str, ...] | list[str],
        place_keys: tuple[str, ...] | list[str],
    ) -> None:
        """没有会话时，由图例或测试写入显隐。有会话时以会话为准。"""
        self._visible_line_keys = tuple(line_keys)
        self._visible_place_keys = tuple(place_keys)

    def _current_line_keys(self) -> tuple[str, ...]:
        if self._session is not None:
            return tuple(self._session.visible_line_keys)
        return self._visible_line_keys

    def _current_place_keys(self) -> tuple[str, ...]:
        if self._session is not None:
            return tuple(self._session.visible_place_keys)
        return self._visible_place_keys

    def _current_name_keys(self) -> tuple[str, ...]:
        if self._session is not None:
            return tuple(self._session.hidden_name_keys)
        return self._hidden_name_keys

    def _show_labels(self) -> bool:
        """旧字段：还有线路名开着就视为打开。真正画不画看隐藏键。"""
        from fx.features.map.presentation.drawing import NameVisibility

        return NameVisibility(self._current_name_keys()).any_line_name_visible()

    def _apply_construction_preset(self) -> None:
        """套用施工平面图的白底。线路、地名和名称的勾选由图例会话处理。"""
        if self._session is None:
            self._visible_line_keys = construction_visible_line_keys()
            self._visible_place_keys = construction_visible_place_keys()
        self._select_combo(self._basemap, _BASEMAPS, "")
        self._pair_tianditu_overlay()
        self._context.setChecked(True)
        self._emit_changed()

    def apply_prefs(self, prefs: MapExportPreviewPrefs) -> None:
        """按上次记住的值填表。不改图名，图名仍跟当前文件走。"""
        widgets = (
            self._size,
            self._width,
            self._height,
            self._basemap,
            self._overlay,
            self._format,
            self._note_heading,
            self._note_body,
            self._note_heading_px,
            self._note_body_px,
            self._sheet_inset,
            self._road_source,
            self._context,
            self._offline_edit,
            self._no_network,
            self._legend,
        )
        for widget in widgets:
            widget.blockSignals(True)
        matched = False
        for index, (_label, width, height) in enumerate(_SIZE_PRESETS):
            if width == prefs.width and height == prefs.height:
                self._size.setCurrentIndex(index)
                matched = True
                break
        if not matched:
            self._size.setCurrentIndex(self._size.count() - 1)
        self._width.setValue(prefs.width)
        self._height.setValue(prefs.height)
        self._select_combo(self._basemap, _BASEMAPS, prefs.basemap_key)
        self._select_combo(self._overlay, _OVERLAYS, prefs.overlay_key)
        needed = paired_basemap(self._current_overlay())
        if needed is not None and self._current_basemap() is None:
            self._select_combo(self._basemap, _BASEMAPS, needed.key)
        self._format.setCurrentIndex(1 if prefs.image_format == ImageFormat.JPEG.value else 0)
        self._note_heading.setText(prefs.note_heading)
        self._note_body.setPlainText(prefs.note_body)
        self._note_heading_px.setValue(prefs.note_heading_px or 18)
        self._note_body_px.setValue(prefs.note_body_px or 13)
        self._sheet_inset.setValue(int(round(prefs.sheet_inset or 28)))
        self.set_road_source(prefs.road_source)
        self._context.setChecked(prefs.include_context)
        self._offline_edit.setText(prefs.offline_data)
        self._no_network.setChecked(not prefs.allow_network)
        self._legend.setChecked(prefs.show_legend)
        if prefs.visible_line_keys:
            self._visible_line_keys = tuple(prefs.visible_line_keys)
        if prefs.visible_place_keys:
            self._visible_place_keys = tuple(prefs.visible_place_keys)
        from fx.features.map.presentation.drawing import migrated_hidden_name_keys

        self._hidden_name_keys = migrated_hidden_name_keys(
            prefs.hidden_name_keys,
            show_labels=prefs.show_labels,
        )
        for widget in widgets:
            widget.blockSignals(False)
        self._refresh_note()

    def _select_combo(
        self,
        combo: QComboBox,
        table: tuple[tuple[str, TileSource | None], ...],
        key: str,
    ) -> None:
        """按数据源标识选中一项。空标识表示不铺或不叠加。"""
        for index, (_label, source) in enumerate(table):
            source_key = "" if source is None else source.key
            if source_key == key:
                combo.setCurrentIndex(index)
                return

    def format_suffix(self) -> str:
        """当前格式对应的文件后缀。"""
        image_format = self._format.currentData()
        return ".jpg" if image_format is ImageFormat.JPEG else ".png"


class MapExportSettingsDialog(QDialog):
    """整图导出的参数对话框。范围取整份地图，不在这里框选。"""

    def __init__(
        self,
        parent: QWidget | None = None,
        *,
        default_title: str = "",
    ) -> None:
        super().__init__(parent)
        self.setWindowTitle("导出地图环境渲染图")
        self.setMinimumWidth(520)

        layout = QVBoxLayout(self)
        hint = QLabel(
            "把这份地图和它周边的河流、道路、村庄一起画成一张图片。"
            "范围自动取整份地图并外扩一圈，无需手动框选。",
            self,
        )
        hint.setWordWrap(True)
        layout.addWidget(hint)

        self._panel = MapExportSettingsPanel(self, default_title=default_title)
        layout.addWidget(self._panel)

        buttons = QDialogButtonBox(
            QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel,
            parent=self,
        )
        buttons.button(QDialogButtonBox.StandardButton.Ok).setText("开始导出")
        buttons.accepted.connect(self.accept)
        buttons.rejected.connect(self.reject)
        layout.addWidget(buttons)

    def settings(self) -> MapExportSettings:
        """读取当前取值。只在 ``exec()`` 返回 Accepted 之后调用。"""
        return self._panel.settings()

    def format_suffix(self) -> str:
        """当前格式对应的文件后缀。"""
        return self._panel.format_suffix()
