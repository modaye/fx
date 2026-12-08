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
    QPushButton,
    QSpinBox,
    QVBoxLayout,
    QWidget,
)

from fx.services.map_export import ExportOptions, ImageFormat
from fx.ui.widgets.tile_sources import (
    AMAP_LABELS,
    AMAP_SATELLITE,
    ESRI_WORLD_IMAGERY,
    OPENSTREETMAP,
    OPENTOPOMAP,
    TileSource,
)

__all__ = ["MapExportSettings", "MapExportSettingsDialog"]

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
    ("地形图 + 村名（OpenTopoMap）", OPENTOPOMAP),
    ("路网图（OpenStreetMap）", OPENSTREETMAP),
    ("卫星影像（高德）", AMAP_SATELLITE),
    ("不铺底图（只在底色上画要素）", None),
)

#: 可叠加的注记层。只有高德注记值得单独叠在影像上。
_OVERLAYS: tuple[tuple[str, TileSource | None], ...] = (
    ("不叠加", None),
    ("中文注记（高德，含村名与路名）", AMAP_LABELS),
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
    jpeg_quality: int = 92
    offline_data: Path | None = None
    """本地 OSM 数据文件。给了它就优先用本地数据，不依赖 Overpass。"""

    allow_network: bool = True
    """是否允许联网查 Overpass。工地现场应关掉。"""

    @property
    def fetch_surroundings(self) -> bool:
        """是否需要取周边要素。开关关掉时既不联网也不读本地数据。"""
        return self.include_context

    def to_options(self) -> ExportOptions:
        """转成渲染器用的不可变选项。"""
        return ExportOptions(
            width=self.width,
            height=self.height,
            image_format=self.image_format,
            basemap=self.basemap,
            overlay=self.overlay,
            draw_project_features=True,
            draw_feature_labels=self.show_labels,
            show_legend=self.show_legend,
            show_scale_bar=self.show_scale_bar,
            title=self.title,
            jpeg_quality=self.jpeg_quality,
        )


class MapExportSettingsDialog(QDialog):
    """导出渲染图的参数面板。"""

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

        form = QFormLayout()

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
        form.addRow("图标题", self._title)

        layout.addLayout(form)

        self._context = QCheckBox("叠加周边河流、道路、村庄", self)
        self._context.setChecked(True)
        layout.addWidget(self._context)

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
        self._scale.setChecked(True)
        layout.addWidget(self._scale)

        self._labels = QCheckBox("显示项目要素名称", self)
        self._labels.setChecked(True)
        layout.addWidget(self._labels)

        self._offline_note = QLabel("", self)
        self._offline_note.setProperty("secondary", True)
        self._offline_note.setWordWrap(True)
        layout.addWidget(self._offline_note)

        buttons = QDialogButtonBox(
            QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel,
            parent=self,
        )
        buttons.button(QDialogButtonBox.StandardButton.Ok).setText("开始导出")
        buttons.accepted.connect(self.accept)
        buttons.rejected.connect(self.reject)
        layout.addWidget(buttons)

        self._size.currentIndexChanged.connect(self._on_preset_changed)
        self._basemap.currentIndexChanged.connect(self._refresh_note)
        self._context.toggled.connect(self._refresh_note)
        self._no_network.toggled.connect(self._refresh_note)
        self._refresh_note()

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
        wants_tiles = self._current_basemap() is not None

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
        self._offline_note.setText(f"将获取{'与'.join(parts)}。失败时自动跳过，仍然出图。")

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

    def settings(self) -> MapExportSettings:
        """读取当前取值。只在 ``exec()`` 返回 Accepted 之后调用。"""
        image_format = self._format.currentData()
        offline_text = self._offline_edit.text().strip()
        return MapExportSettings(
            width=self._width.value(),
            height=self._height.value(),
            image_format=image_format if isinstance(image_format, ImageFormat) else ImageFormat.PNG,
            basemap=self._current_basemap(),
            overlay=self._current_overlay(),
            include_context=self._context.isChecked(),
            show_labels=self._labels.isChecked(),
            show_legend=self._legend.isChecked(),
            show_scale_bar=self._scale.isChecked(),
            title=self._title.currentText().strip(),
            offline_data=Path(offline_text) if offline_text else None,
            allow_network=not self._no_network.isChecked(),
        )

    def format_suffix(self) -> str:
        """当前格式对应的文件后缀。"""
        image_format = self._format.currentData()
        return ".jpg" if image_format is ImageFormat.JPEG else ".png"
