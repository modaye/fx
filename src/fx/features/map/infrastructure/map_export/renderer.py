"""把「项目要素 + 附近河流道路村庄 + 底图」画成一张静态图片。

## 为什么不用预览画布

预览画布是交互式的：拖动时要跟手、缩放会跨档位、瓦片异步到达后重画。
导出需要的是完全相反的性质——一次画完、结果确定、不依赖事件循环。

因此这里是一条独立的绘制管线：``QImage`` 离屏 + ``QPainter``，同步取全瓦片，
坐标全部走同一套 Web 墨卡托变换。好处是可以在后台线程里跑，也不会因为
窗口被遮挡、最小化而拿到半张图。

## 分层顺序

自下而上：底图瓦片 → 上下文线面 → 上下文点与名称 → 项目要素 → 图例与比例尺。
上下文比项目要素淡、比底图重，这样"我这条线在什么环境里"一眼能看清。

## 坐标系

统一到 WGS84 Web 墨卡托：

* 项目要素：按 ``source_crs`` 纠偏后投影（复用 :class:`WebMercatorProjector`）。
* 上下文：OSM 数据本来就是 WGS84，直接投。
* 瓦片：``WGS84`` 源直接贴；``GCJ02`` 源按四角仿射纠偏后贴。

三者在同一平面上，所以能精确叠在一起。
"""

from __future__ import annotations

import math
import re
from collections.abc import Callable
from dataclasses import dataclass, replace
from enum import Enum

from loguru import logger
from PySide6.QtCore import QPointF, QRectF, QSizeF, Qt
from PySide6.QtGui import (
    QColor,
    QFont,
    QFontMetrics,
    QImage,
    QPainter,
    QPainterPath,
    QPen,
    QPolygonF,
    QTransform,
)

from fx.features.map.infrastructure.map_annotations.model import AnnotationDocument
from fx.features.map.infrastructure.map_annotations.symbols import SymbolLibrary, default_symbol_library
from fx.features.map.infrastructure.map_context.model import (
    ContextBundle,
    ContextCategory,
    ContextFeature,
    category_spec,
)
from fx.features.map.infrastructure.map_export.name_visibility import KEY_MASTER, NameVisibility
from fx.features.map.infrastructure.map_export.sheet_edit import (
    LEGEND_COLUMNS,
    LegendCell,
    MARKER_SIZE,
    PLACE_SIZE,
    PlacedText,
    SheetFacts,
    SheetPlace,
    SheetPolyline,
    SheetView,
    category_line_key,
    decode_legend_cells,
    feature_style_key,
    legend_cells_for_sheet,
    legend_cells_or_default,
    legend_includes_north,
    line_feature_id,
    normalize_visible_line_keys,
    lonlat_to_mercator,
    marker_color,
    marker_icon_name,
    normalize_visible_place_keys,
    place_feature_id,
    place_level,
    place_mark_kind,
    resolved_line_styles,
)
from fx.features.map.infrastructure.map_export.tile_fetcher import (
    TileFetcher,
    covering_tile_keys,
    tile_pixel_rect,
)
from fx.features.map.infrastructure.ovital.model import (
    GeometryKind,
    MapDocument,
    MapFeature,
    MapPart,
    SourceCrs,
)
from fx.features.map.infrastructure.ovital.projection import (
    TILE_PIXELS,
    WebMercatorProjector,
    mercator_to_lonlat,
    zoom_for_scale,
)
from fx.features.map.drawing.annotation_painter import (
    draw_north_arrow,
    icon_geometry,
    legend_north_arrow_layout,
    paint_lines,
    paint_north_arrow,
    paint_pins,
    paint_text_boxes,
)
from fx.features.map.drawing.map_theme import (
    DEFAULT_LINE_WIDTH,
    HALO_COLOR,
    LABEL_COLOR,
    MAX_LINE_WIDTH,
    MIN_LINE_WIDTH,
    folder_color,
)
from fx.features.map.drawing.tile_sources import TileGrid, TileSource

__all__ = [
    "ExportOptions",
    "ExportResult",
    "ImageFormat",
    "render_map_image",
    "clip_polyline_to_bounds",
    "clip_polyline_to_quad",
    "layout_sheet_labels",
    "viewport_aabb",
    "viewport_pixel_rect",
    "fit_note_beside_legend",
    "fit_note_inside_sheet",
]

_SHEET_SIDE_RATIO = 0.06
"""左右留白占图宽的比例，线路不贴边。"""

_SHEET_MIN_SIDE = 24
_SHEET_TOP_RATIO = 0.10
"""上边留给图名。图名与上边框、内框都要留出空隙。"""

_SHEET_BOTTOM_RATIO = 0.34
"""下边留给说明和图例。要比说明和图例本身更高，避免预览里互相压住。"""

_SHEET_MIN_TOP = 36
_SHEET_MIN_BOTTOM = 160

_PAPER = QColor("#ffffff")
"""图面底色。留白和没有底图的地方都是白纸。"""

_PLACEHOLDER_NAME = re.compile(r"^(?:marker|\d+(?:[_.]\d+)?(?:\s*线)?)$", re.IGNORECASE)
_LINE_LABEL_GAP = 6.0
"""线路名称默认贴在线左侧时，文字右缘与线点之间的空隙。"""
"""没有实际含义的名字。线上不标这种占位。"""

_LEGEND_FONT_PX = 13
"""比例尺文字字号。图例表格另按图宽缩放。"""

_TITLE_COLOR = QColor("#1a4f9c")
"""图名颜色。字距拉开，下面一条同色横线。"""

_NOTE_HEADING_COLOR = QColor("#e36c09")
"""左下角说明的小标题。"""

_NOTE_BODY_COLOR = QColor("#1a1a1a")
_LEGEND_GRID_COLOR = QColor("#1d4e89")
"""图例表格的框线。"""

_SHEET_LEGEND_COLUMNS = LEGEND_COLUMNS
"""施工图例列数。格子内容由调用方传入或回落到 :data:`LEGEND_CELLS`。"""

_SCALE_BAR_WIDTH_RATIO = 0.18
"""比例尺长度占图宽的比例，再取整到 1/2/5×10ⁿ 米。"""

_PADDING_RATIO = 0.05
"""要素外接框四周留白，占可用短边的比例。"""

_MIN_ZOOM = 3
_MAX_TILE_COUNT = 400
"""一次导出最多取多少张瓦片。超了自动降级。"""

_MAX_CORRECTION_ZOOM = 18
"""GCJ-02 纠偏时逐角调用的最高级别。再高没必要，仿射解更稳。"""


class ImageFormat(Enum):
    """导出图片格式。"""

    PNG = "png"
    """无损，适合贴进文档、报告。"""

    JPEG = "jpg"
    """有损但体积小，适合发邮件。"""


@dataclass(frozen=True, slots=True)
class ExportOptions:
    """一次导出的全部可调参数。不可变，便于缓存和跨线程传递。"""

    width: int = 1600
    """导出图宽度，像素。"""

    height: int = 1200
    """导出图高度，像素。"""

    image_format: ImageFormat = ImageFormat.PNG

    basemap: TileSource | None = None
    """底图数据源。``None`` 表示不铺底图，只在底色上画要素。"""

    overlay: TileSource | None = None
    """叠加的参考瓦片层（如中文注记）。``None`` 表示不叠。"""

    max_zoom: int = 16
    """底图最高级别上限。级别越高越清晰，下载量也越大。"""

    padding_ratio: float = _PADDING_RATIO
    """要素外接框四周的留白比例。"""

    note_heading_px: int = 0
    """说明小标题字号。0 表示按图宽自动。"""

    note_body_px: int = 0
    """说明正文字号。0 表示按图宽自动。"""

    bake_annotation_lines: bool = True
    """是否把手绘折线画进图片。预览关掉，折线留在图面上可选、可改样式、可关长度。"""

    draw_project_features: bool = True
    """是否绘制项目自己的要素（``.ovkml`` / ``.ovobj`` 内容）。"""

    draw_feature_labels: bool = True
    """旧开关。关掉时等同于名称总开关关闭；细项以 ``hidden_name_keys`` 为准。"""

    show_legend: bool = True
    """是否绘制图例。"""

    show_scale_bar: bool = True
    """是否绘制比例尺。"""

    title: str = ""
    """图名。写在上边留白正中，字距拉开并带下划线。空串表示不写。"""

    subtitle: str = ""
    """标题下的副标题，通常写坐标系与数据来源。"""

    note_heading: str = ""
    """左下角说明的小标题，例如「工程简要说明」。空串表示不写这一行。"""

    note_body: str = ""
    """左下角说明正文。按宽度自动换行。空串表示不写正文。"""

    font_family: str = "Microsoft YaHei"
    """标注与图例使用的字体。"""

    jpeg_quality: int = 92
    """JPEG 质量，1~100。PNG 忽略此项。"""

    allow_network: bool = True
    """是否允许联网取瓦片。``False`` 时只用磁盘已有的。"""

    annotations: AnnotationDocument | None = None
    """用户在图上添加的符号、折线与文本框。``None`` 表示不画标注层。"""

    symbols: SymbolLibrary | None = None
    """符号库，用于把标注里的 ``symbol_key`` 解析成图标。``None`` 时用进程默认库。"""

    map_rotation: float = 0.0
    """地图逆时针旋转角（弧度）。指北针按 ``-map_rotation`` 保持真北。"""

    north_arrow_pos: tuple[float, float] | None = None
    """指北针中心相对图宽高的比例。``None`` 表示默认右上角。仅当图例含指北针项时绘制。"""

    sheet_chrome: bool = True
    """是否把图名、说明、图例和外边框画进图片。

    预览关掉它：这几层留在图面上单独拖、单独改字，不必每次重画底图。
    保存时打开，成品和预览上摆好的位置一致。
    """

    title_pos: tuple[float, float] | None = None
    """图名左上角，相对图宽高的比例。``None`` 表示用默认位置。"""

    note_pos: tuple[float, float] | None = None
    """说明文字左上角，相对图宽高的比例。``None`` 表示用默认位置。"""

    note_width: float = 0.0
    """说明框宽度，相对图宽的比例。``0`` 表示按文字自动收窄。"""

    legend_pos: tuple[float, float] | None = None
    """图例左上角，相对图宽高的比例。``None`` 表示用默认位置。"""

    source_crs: SourceCrs | None = None
    """出图坐标系。``None`` 时跟随文件声明；地图页改过坐标系时传入覆盖值。"""

    viewport: tuple[float, float, float, float] | None = None
    """手动指定的导出范围，Web 墨卡托米 ``(west, south, east, north)``。

    ``None`` 时按数据自动求范围。用户在画布上框选一块区域导出时传这个，
    才能做到"我框哪儿就出哪儿"。框选用世界坐标而不是屏幕像素：
    两者换算依赖当时的窗口尺寸，存屏幕像素换个窗口就错位。
    走廊放平时这块是屏幕矩形四角的外接盒，只给周边查询用；真正裁剪看
    ``viewport_quad``。
    """

    viewport_quad: tuple[tuple[float, float], ...] | None = None
    """框选屏幕矩形的四个世界坐标角。

    走廊放平后，屏幕上的正框在墨卡托平面上是斜的。只拿外接盒出图，
    成品会多出框外的地，裁剪边也会变成斜的。有这四个角时按斜框裁。
    """

    bake_overlay: bool = True
    """是否把线路、地名画进图片。

    预览关掉它：这些是图面上的独立对象，用户改颜色、拖图标都不必重画底图。
    保存时打开，按同样的样式和坐标画进成品。
    """

    bake_annotation_pins: bool = True
    """是否把标注图钉画进图片。

    预览关掉它：图钉留在图面上，拖动后写回经纬度。保存时打开。
    """

    line_styles: tuple[tuple[str, str, float], ...] = ()
    """用户改过的线条样式，``(key, 颜色, 线宽)``。空则用图例默认值。"""

    visible_line_keys: tuple[str, ...] | None = None
    """要画的线条种类。``None`` 表示全部显示。空列表表示一项都不画。"""

    visible_place_keys: tuple[str, ...] | None = None
    """要画的地名级别：``city`` / ``town`` / ``village``。``None`` 表示全部，空列表表示都不画。"""

    placed_markers: tuple[tuple[str, float, float], ...] = ()
    """用户从图例拖上图的设施，``(符号名, 经度, 纬度)``。"""

    legend_icons: tuple[tuple[str, str], ...] = ()
    """非线条图例的自定义图标，``(符号名, 图片路径)``。"""

    legend_labels: tuple[tuple[str, str], ...] = ()
    """非线条图例的自定义名称，``(符号名, 显示名)``。"""

    line_label_pos: tuple[tuple[str, str, float, float], ...] = ()
    """用户拖过的线路名称，``(样式键, 文字, 经度, 纬度)``。"""

    free_texts: tuple[PlacedText, ...] = ()
    """用户添加的文字。位置是图幅比例，外观在 :class:`PlacedText` 里。"""

    legend_cells: tuple[tuple[str, str, str, str, str, float], ...] = ()
    """当前图例格子。空表示用内置模板。"""

    hidden_feature_ids: tuple[str, ...] = ()
    """预览里删掉的线路/地名，导出时跳过。"""

    hidden_name_keys: tuple[str, ...] = ()
    """关掉的名称键。线路和地名对象仍按显隐勾选绘制。"""

    show_annotation_lengths: bool = True
    """是否画出手绘折线的长度文字。关掉后线还在，只是不写里程。"""


@dataclass(frozen=True, slots=True)
class ExportResult:
    """导出结果：图片本身，以及一份可以写进状态栏的统计。"""

    image: QImage
    """渲染好的图片。调用方负责保存或编码。"""

    feature_count: int = 0
    """画上的项目要素数。"""

    context_counts: tuple[tuple[ContextCategory, int], ...] = ()
    """周边要素按类别的计数，用于图例和提示。"""

    tile_count: int = 0
    """实际画上的瓦片数。"""

    zoom: int = 0
    """实际使用的瓦片级别。"""

    basemap_missing: bool = False
    """底图一张都没取到。图片仍然有效，但只有要素和上下文。"""

    warnings: tuple[str, ...] = ()
    """渲染过程中值得告诉用户的情况。"""

    facts: SheetFacts | None = None
    """线路和地名的像素几何。预览用它建可编辑对象，不把它们烘进底图。"""

    @property
    def context_count(self) -> int:
        """周边要素总数。"""
        return sum(count for _category, count in self.context_counts)

    def summary(self) -> str:
        """一句话结果说明，给状态栏或消息框用。"""
        parts = [f"{self.image.width()}×{self.image.height()} 像素"]
        if self.feature_count:
            parts.append(f"{self.feature_count} 个项目要素")
        if self.context_count:
            parts.append(f"{self.context_count} 个周边要素")
        if self.tile_count:
            parts.append(f"{self.tile_count} 张底图瓦片（z{self.zoom}）")
        elif self.basemap_missing:
            parts.append("底图不可用")
        return "，".join(parts)

    def context_note(self) -> str:
        """周边要素按类别的一句话统计，例如「河流 3、高速公路 2、村庄 7」。"""
        return "、".join(
            f"{category_spec(category).legend} {count}" for category, count in self.context_counts
        )


@dataclass(frozen=True, slots=True)
class SheetFrame:
    """
    一张图的留白。

    线路只画在内框里。上边放图名，下边大约是内框高度的一半，放说明和图例。
    """

    left: int
    top: int
    content_width: int
    content_height: int
    bottom: int

    def content_rect(self) -> QRectF:
        """线路和底图占用的矩形。"""
        return QRectF(self.left, self.top, self.content_width, self.content_height)


def sheet_frame(width: int, height: int) -> SheetFrame:
    """
    按图幅算出四周留白。

    上边留给图名，下边留给说明和图例。默认比旧的半块更紧，
    说明和图例仍不贴边。图太矮时按同一比例缩小，保证线路区域还在。
    """
    side = max(_SHEET_MIN_SIDE, round(width * _SHEET_SIDE_RATIO))
    if side * 2 + 64 > width:
        side = max(8, (width - 64) // 2)
    content = max(height / (1 + _SHEET_TOP_RATIO + _SHEET_BOTTOM_RATIO), 1)
    top = max(float(_SHEET_MIN_TOP), content * _SHEET_TOP_RATIO)
    bottom = max(float(_SHEET_MIN_BOTTOM), content * _SHEET_BOTTOM_RATIO)
    total = top + content + bottom
    if total > height:
        scale = height / total
        top *= scale
        content *= scale
        bottom *= scale
    else:
        bottom += height - total
    top_px = max(0, round(top))
    content_px = max(1, round(content))
    if top_px + content_px > height:
        content_px = max(1, height - top_px)
    bottom_px = max(0, height - top_px - content_px)
    return SheetFrame(side, top_px, width - side * 2, content_px, bottom_px)


class _View:
    """
    世界坐标（WGS84 墨卡托米）→ 导出图像素。

    单独抽出来而不用 ``MapCamera``，是因为导出不需要交互式的 ``recenter_on``，
    只需要一次性的中心 + 比例。换算公式与 :meth:`MapCamera.world_to_screen` 一致
    （含绕中心旋转、y 轴翻转），否则走廊放平后导出图会对不上预览。

    线路画在内框中心，不铺满整张纸。上下留白留给图名、说明和图例。
    """

    __slots__ = (
        "center_x",
        "center_y",
        "content_height",
        "content_width",
        "origin_x",
        "origin_y",
        "rotation",
        "scale",
        "_cos",
        "_sin",
    )

    def __init__(
        self,
        center_x: float,
        center_y: float,
        scale: float,
        *,
        origin_x: float,
        origin_y: float,
        content_width: int,
        content_height: int,
        rotation: float = 0.0,
    ) -> None:
        self.center_x = center_x
        self.center_y = center_y
        self.scale = scale
        self.origin_x = origin_x
        self.origin_y = origin_y
        self.content_width = content_width
        self.content_height = content_height
        self.rotation = rotation
        self._sin = math.sin(rotation)
        self._cos = math.cos(rotation)

    def content_origin(self) -> tuple[float, float]:
        """内框左上角在整张图上的像素位置。瓦片矩形是相对内框算的，贴的时候要加上它。"""
        return (
            self.origin_x - self.content_width / 2,
            self.origin_y - self.content_height / 2,
        )

    def to_pixel(self, x: float, y: float) -> QPointF:
        """世界坐标 → 图像像素。屏幕 y 向下，所以世界 y 取反。"""
        dx = x - self.center_x
        dy = y - self.center_y
        rx = self._cos * dx - self._sin * dy
        ry = self._sin * dx + self._cos * dy
        return QPointF(self.origin_x + rx * self.scale, self.origin_y - ry * self.scale)

    def pixel_to_world(self, sx: float, sy: float) -> tuple[float, float]:
        """图像像素 → 墨卡托米。比例为 0 时回到中心。"""
        if self.scale == 0:
            return self.center_x, self.center_y
        rx = (sx - self.origin_x) / self.scale
        ry = -(sy - self.origin_y) / self.scale
        dx = self._cos * rx + self._sin * ry
        dy = -self._sin * rx + self._cos * ry
        return self.center_x + dx, self.center_y + dy

    def transform(self) -> QTransform:
        """世界坐标 → 图像像素的 ``QTransform``，供贴瓦片时用。"""
        mapped = QTransform()
        mapped.translate(self.origin_x, self.origin_y)
        mapped.scale(self.scale, -self.scale)
        mapped.rotate(math.degrees(self.rotation))
        mapped.translate(-self.center_x, -self.center_y)
        return mapped

    def visible_bounds(self) -> tuple[float, float, float, float]:
        """内框四角在墨卡托平面上的外接矩形。旋转后会比轴对齐框略大。"""
        left = self.origin_x - self.content_width / 2
        top = self.origin_y - self.content_height / 2
        right = left + self.content_width
        bottom = top + self.content_height
        corners = (
            self.pixel_to_world(left, top),
            self.pixel_to_world(right, top),
            self.pixel_to_world(right, bottom),
            self.pixel_to_world(left, bottom),
        )
        xs = [point[0] for point in corners]
        ys = [point[1] for point in corners]
        return min(xs), min(ys), max(xs), max(ys)


def render_map_image(
    document: MapDocument | None,
    context: ContextBundle | None,
    options: ExportOptions,
    *,
    should_stop=None,
    on_progress=None,
) -> ExportResult:
    """
    渲染一张导出图。

    参数:
        document: 项目要素。``None`` 表示只画上下文（纯周边环境图）。
        context: 周边要素。``None`` 或空 bundle 表示不画上下文层。
        options: 导出参数。
        should_stop: 可选中断回调。
        on_progress: 可选进度回调，绘制底图和要素时报告当前步骤。

    返回:
        :class:`ExportResult`，含图片与统计。

    异常:
        ValueError: 没有任何可画内容，或导出尺寸非法。
    """
    if options.width < 64 or options.height < 64:
        raise ValueError(f"导出尺寸过小: {options.width}×{options.height}")

    warnings: list[str] = []
    projector = WebMercatorProjector(_effective_crs(document, options))
    context_projector = WebMercatorProjector(SourceCrs.WGS84)

    # 先无条件投影一遍：导出范围由**数据**决定，与"要不要画这一层"无关。
    # 否则勾掉"绘制项目要素"就会连视野一起改变，导出图内容会莫名地跳。
    feature_shapes = _project_features(document, projector)
    # 视野仍按取到的全部周边计算，避免勾掉县道后图幅跳动。
    context_layers = _project_context(context, context_projector)

    bounds = _merge_bounds(
        [shape.bounds for shape in feature_shapes]
        + [shape.bounds for layer in context_layers for shape in layer.shapes]
    )
    if bounds is None:
        raise ValueError("没有可绘制的要素：请确认地图文件里有内容，或打开了周边要素层。")

    if not options.draw_project_features:
        feature_shapes = []

    frame = sheet_frame(options.width, options.height)
    view = _build_view(bounds, options, frame)
    facts = _collect_facts(feature_shapes, context, context_projector, view, options, frame)
    image = QImage(options.width, options.height, QImage.Format.Format_RGB32)
    image.fill(_PAPER)

    painter = QPainter(image)
    tile_count = 0
    basemap_missing = False
    zoom = 0
    try:
        painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        painter.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform, True)
        painter.setRenderHint(QPainter.RenderHint.TextAntialiasing, True)

        painter.save()
        try:
            painter.setClipRect(frame.content_rect())
            clip_quad = _viewport_quad(options)
            if clip_quad is not None:
                painter.setClipPath(
                    _viewport_clip_path(view, clip_quad),
                    Qt.ClipOperation.IntersectClip,
                )
            if options.basemap is not None and on_progress is not None:
                on_progress("正在铺底图…")
            tile_count, zoom, basemap_missing = _paint_basemap(
                painter,
                view,
                options,
                warnings,
                should_stop=should_stop,
                on_progress=on_progress,
            )
            if options.bake_overlay:
                if on_progress is not None:
                    on_progress("正在画线路、河流和地名…")
                _paint_sheet_vectors(painter, facts, options)
            # 图钉 / 折线跟着线路走，留在内框里。说明框贴在下边留白，不参与裁剪。
            if options.bake_annotation_lines:
                _paint_annotation_lines(painter, view, options)
            if options.bake_annotation_pins:
                _paint_annotation_pins(painter, view, options)
        finally:
            # 底图或要素中途抛错时也要把裁剪状态还回去，否则 painter.end()
            # 会报「还有未恢复的 save」。
            painter.restore()
        _paint_annotation_texts(painter, image, options)
        # 成品图例是施工图例表。旧的「只列已落符号」表格不再画，避免预览里叠两份。
        # 预览底图不烘指北针：预览画布自己画一层，拖完再按同一坐标出成品。
        if options.bake_overlay or options.sheet_chrome:
            _paint_sheet_north_arrow(painter, image, options)
        if options.show_scale_bar:
            _paint_scale_bar(painter, image, view, options, frame)
        if options.sheet_chrome:
            if on_progress is not None:
                on_progress("正在画图框、图例和说明…")
            if options.show_legend:
                _paint_sheet_legend(painter, image, options)
            _paint_header(painter, image, options, frame)
            _paint_note(painter, image, options, frame)
            _paint_sheet_border(painter, image.width(), image.height())
        if options.bake_overlay:
            _paint_placed_markers(painter, view, options)
            _paint_free_texts(painter, image, options)
    finally:
        painter.end()

    counts = _count_categories(context_layers)
    return ExportResult(
        image=image,
        feature_count=len(feature_shapes),
        context_counts=counts,
        tile_count=tile_count,
        zoom=zoom,
        basemap_missing=basemap_missing,
        warnings=tuple(warnings),
        facts=facts,
    )


# --------------------------------------------------------------- 数据结构


@dataclass(slots=True)
class _Shape:
    """一个待绘制要素的投影结果。世界坐标，像素级抽稀在绘制时做。"""

    parts: list[tuple[QPolygonF, bool]]
    """每段几何：折线点集，以及是否闭合。"""

    points: list[QPointF]
    """点要素。"""

    color: QColor
    width: float
    label: str
    label_anchor: QPointF | None
    bounds: tuple[float, float, float, float] | None
    folder: str = ""

    feature_id: str = ""
    """项目要素自己的 id。名称树按这个键关掉单个对象的名字。"""

    category: ContextCategory | None = None
    """上下文要素的类别。项目要素为 ``None``。"""


@dataclass(slots=True)
class _ContextLayer:
    """上下文的一类要素，已按类别配好样式。"""

    category: ContextCategory
    shapes: list[_Shape]


def _effective_crs(document: MapDocument | None, options: ExportOptions | None = None) -> SourceCrs:
    """出图坐标系。选项覆盖优先，其次文件声明，都没有时按 WGS84。"""
    if options is not None and options.source_crs is not None:
        chosen = options.source_crs
        return SourceCrs.WGS84 if chosen is SourceCrs.UNKNOWN else chosen
    if document is None:
        return SourceCrs.WGS84
    return document.source_crs


def _project_part(part: MapPart, projector: WebMercatorProjector, deviation: float) -> tuple[QPolygonF, bool] | None:
    """
    把一段几何投影并抽稀成折线。

    抽稀按**世界坐标**阈值做，阈值由绘制时的屏幕比例换算而来，调用方传入。
    首尾点始终保留，闭合环保持闭合。
    """
    vertices = part.vertices
    if len(vertices) < 2:
        return None
    xs, ys = projector.project_vertices(vertices)
    points: list[QPointF] = [QPointF(float(xs[0]), float(ys[0]))]
    last_x, last_y = float(xs[0]), float(ys[0])
    for index in range(1, len(xs)):
        x, y = float(xs[index]), float(ys[index])
        if abs(x - last_x) >= deviation or abs(y - last_y) >= deviation:
            points.append(QPointF(x, y))
            last_x, last_y = x, y
    end = QPointF(float(xs[-1]), float(ys[-1]))
    if points[-1] != end:
        points.append(end)
    closed = part.kind is GeometryKind.RING
    if closed and points[0] != points[-1]:
        points.append(points[0])
    return QPolygonF(points), closed


ViewportQuad = tuple[tuple[float, float], ...]
"""框选四角，顺序为屏幕矩形的左上、右上、右下、左下投到墨卡托后的点。"""


def viewport_aabb(
    viewport: tuple[float, float, float, float] | None,
    quad: ViewportQuad | None = None,
) -> tuple[float, float, float, float] | None:
    """框选的轴对齐外接盒。有四角时以外接盒包住这四个角。"""
    if quad:
        xs = [point[0] for point in quad]
        ys = [point[1] for point in quad]
        return min(xs), min(ys), max(xs), max(ys)
    return viewport


def _viewport_quad(options: ExportOptions) -> ViewportQuad | None:
    """这次导出真正要裁的四角。没给斜框时，用外接盒的四个角。"""
    if options.viewport_quad and len(options.viewport_quad) >= 4:
        return tuple(options.viewport_quad[:4])
    if options.viewport is None:
        return None
    west, south, east, north = options.viewport
    return ((west, north), (east, north), (east, south), (west, south))


def clip_polyline_to_quad(
    points: list[tuple[float, float]],
    quad: ViewportQuad,
) -> list[list[tuple[float, float]]]:
    """把折线裁到凸四边形内。走廊放平后的框选走这里。"""
    if len(points) < 2 or len(quad) < 3:
        return []
    pieces: list[list[tuple[float, float]]] = []
    current: list[tuple[float, float]] = []
    for index in range(1, len(points)):
        clipped = _clip_segment_to_quad(points[index - 1], points[index], quad)
        if clipped is None:
            if len(current) >= 2:
                pieces.append(current)
            current = []
            continue
        start, end = clipped
        if not current:
            current = [start, end]
        elif _same_point(current[-1], start):
            current.append(end)
        else:
            if len(current) >= 2:
                pieces.append(current)
            current = [start, end]
    if len(current) >= 2:
        pieces.append(current)
    return pieces


def clip_polyline_to_viewport(
    points: list[tuple[float, float]],
    options: ExportOptions,
) -> list[list[tuple[float, float]]]:
    """按这次导出的框选裁折线。没有框选时原样返回。"""
    quad = _viewport_quad(options)
    if quad is None:
        return [points]
    if options.viewport_quad:
        return clip_polyline_to_quad(points, quad)
    assert options.viewport is not None
    return clip_polyline_to_bounds(points, options.viewport)


def clip_polyline_to_bounds(
    points: list[tuple[float, float]],
    bounds: tuple[float, float, float, float],
) -> list[list[tuple[float, float]]]:
    """
    把折线裁到矩形内，框外的段丢掉。

    横穿框选的路只留下框内那一截，两端在框外的部分不再带进平面图。
    """
    if len(points) < 2:
        return []
    pieces: list[list[tuple[float, float]]] = []
    current: list[tuple[float, float]] = []
    for index in range(1, len(points)):
        clipped = _clip_segment(points[index - 1], points[index], bounds)
        if clipped is None:
            if len(current) >= 2:
                pieces.append(current)
            current = []
            continue
        start, end = clipped
        if not current:
            current = [start, end]
        elif _same_point(current[-1], start):
            current.append(end)
        else:
            if len(current) >= 2:
                pieces.append(current)
            current = [start, end]
    if len(current) >= 2:
        pieces.append(current)
    return pieces


def _same_point(left: tuple[float, float], right: tuple[float, float]) -> bool:
    return abs(left[0] - right[0]) <= 1e-6 and abs(left[1] - right[1]) <= 1e-6


def viewport_pixel_rect(
    view: _View,
    viewport: tuple[float, float, float, float] | ViewportQuad,
) -> QRectF:
    """框选四角投到图像素后的外接矩形。比例不合时，这块比线路区小。"""
    corners = _quad_pixels(view, viewport)
    xs = [point.x() for point in corners]
    ys = [point.y() for point in corners]
    return QRectF(min(xs), min(ys), max(xs) - min(xs), max(ys) - min(ys))


def _quad_pixels(
    view: _View,
    viewport: tuple[float, float, float, float] | ViewportQuad,
) -> tuple[QPointF, ...]:
    """框选角点投到图像素。"""
    if viewport and isinstance(viewport[0], tuple):
        return tuple(view.to_pixel(point[0], point[1]) for point in viewport)  # type: ignore[index]
    west, south, east, north = viewport  # type: ignore[misc]
    return (
        view.to_pixel(west, south),
        view.to_pixel(east, south),
        view.to_pixel(east, north),
        view.to_pixel(west, north),
    )


def _viewport_clip_path(
    view: _View,
    viewport: tuple[float, float, float, float] | ViewportQuad,
) -> QPainterPath:
    """框选范围在图上的裁剪路径。旋转后仍按四角围成的四边形裁。"""
    path = QPainterPath()
    path.addPolygon(QPolygonF(list(_quad_pixels(view, viewport))))
    path.closeSubpath()
    return path


_PLACE_LABEL_PRIORITY = {"city": 0, "town": 2, "village": 4}
_LINE_LABEL_GAP_PX = 6.0
_LABEL_CROWD_GAP_PX = 10.0
"""名称之间至少留这么宽。再近就算拥挤，先收起；图面放大、间距够了再显示。"""
_LINE_LABEL_PRIORITY = {
    "route": 0,
    "kv": 0,
    "highway": 1,
    "national": 2,
    "provincial": 3,
    "river": 4,
    "railway": 5,
    "county": 6,
    "road": 7,
    "track": 8,
}
"""路名摆放顺序。高等级和带编号的路先占位置，街道名让路。"""
_NUMBERED_ROAD_NAME = re.compile(r"^[GSX]\d", re.IGNORECASE)


def layout_sheet_labels(
    facts: SheetFacts,
    font_family: str,
    reserved: tuple[QRectF, ...] | list[QRectF] = (),
    *,
    include_place: Callable[[SheetPlace], bool] | None = None,
    include_place_name: Callable[[SheetPlace], bool] | None = None,
    include_line_label: Callable[[SheetPolyline], bool] | None = None,
) -> SheetFacts:
    """
    地名重叠时挪开；路名按默认位置摆，挨得太近就收起。

    符号和线条仍留在原位。市县优先于乡镇，乡镇优先于村庄。
    路名先放高等级和带编号的路。图面放大后间距变大，原先收起的名字可以再出现。
    ``reserved`` 是设施图标和名称已经占住的框，地名和路名要躲开它们。
    没画出来的地名和路名不占位置，避免把还能看见的名字挤掉。
    """
    occupied: list[QRectF] = list(reserved)
    places = list(facts.places)
    lines = list(facts.lines)
    place_font = QFont(font_family)
    place_font.setPixelSize(13)
    place_metrics = QFontMetrics(place_font)
    line_font = QFont(font_family)
    line_font.setPixelSize(14)
    line_metrics = QFontMetrics(line_font)
    place_drawn = include_place or (lambda _place: True)
    place_named = include_place_name or (lambda _place: True)
    line_named = include_line_label or (lambda _line: True)

    order = sorted(
        range(len(places)),
        key=lambda index: (
            _PLACE_LABEL_PRIORITY.get(places[index].level, 3),
            places[index].y,
            places[index].x,
        ),
    )
    laid_places = list(places)
    for index in order:
        place = places[index]
        if not place_drawn(place):
            continue
        mark = QRectF(
            place.x - PLACE_SIZE / 2,
            place.y - PLACE_SIZE / 2,
            PLACE_SIZE,
            PLACE_SIZE,
        )
        if not place.name or not place_named(place):
            occupied.append(mark)
            continue
        width = float(place_metrics.horizontalAdvance(place.name))
        height = float(place_metrics.height())
        chosen = _first_free_rect(
            _place_name_candidates(place, width, height),
            occupied,
            gap=_LABEL_CROWD_GAP_PX,
        )
        if chosen is None:
            laid_places[index] = replace(place, hide_name=True, name_at=None)
            occupied.append(mark)
            continue
        laid_places[index] = replace(
            place,
            hide_name=False,
            name_at=(chosen.x(), chosen.y() + height * 0.75),
        )
        occupied.append(chosen)
        occupied.append(mark)

    laid_lines = list(lines)
    labeled = [
        index
        for index, line in enumerate(lines)
        if line.label and line.label_at is not None and line_named(line)
    ]
    labeled.sort(key=lambda index: _line_label_rank(lines[index]))
    for index in labeled:
        line = lines[index]
        width = float(line_metrics.horizontalAdvance(line.label))
        height = float(line_metrics.height())
        chosen = _line_name_box(line.label_at, width, height, facts.content[0])
        if _rect_crowds(chosen, occupied, _LABEL_CROWD_GAP_PX):
            laid_lines[index] = replace(line, hide_label=True)
            continue
        laid_lines[index] = replace(
            line,
            hide_label=False,
            label_at=(chosen.right() + _LINE_LABEL_GAP_PX, chosen.y() + height * 0.35),
        )
        occupied.append(chosen)

    laid = replace(facts, places=tuple(laid_places), lines=tuple(laid_lines))
    return _hide_painted_label_overlaps(
        laid,
        font_family,
        reserved,
        include_place_name=place_named,
        include_line_label=line_named,
    )


def _hide_painted_label_overlaps(
    facts: SheetFacts,
    font_family: str,
    reserved: tuple[QRectF, ...] | list[QRectF],
    *,
    include_place_name: Callable[[SheetPlace], bool] | None = None,
    include_line_label: Callable[[SheetPolyline], bool] | None = None,
) -> SheetFacts:
    """
    按预览和成品各自落笔的字框再查一遍。

    两处基线不完全相同，所以分开量。任一处叠字或挨得太近，路名让给地名和高等级路名。
    """
    place_font = QFont(font_family)
    place_font.setPixelSize(13)
    place_metrics = QFontMetrics(place_font)
    line_font = QFont(font_family)
    line_font.setPixelSize(14)
    line_metrics = QFontMetrics(line_font)
    occupied_preview: list[QRectF] = list(reserved)
    occupied_export: list[QRectF] = list(reserved)
    place_named = include_place_name or (lambda _place: True)
    line_named = include_line_label or (lambda _line: True)
    for place in facts.places:
        if not place_named(place):
            continue
        box = _painted_place_name_box(place, place_metrics)
        if box is not None:
            occupied_preview.append(box)
            occupied_export.append(box)
    laid_lines = list(facts.lines)
    labeled = [
        index
        for index, line in enumerate(laid_lines)
        if line.label and line.label_at is not None and not line.hide_label and line_named(line)
    ]
    labeled.sort(key=lambda index: _line_label_rank(laid_lines[index]))
    for index in labeled:
        line = laid_lines[index]
        preview_box = _preview_line_name_box(line, line_metrics, facts.content[0])
        export_box = _export_line_name_box(line, line_metrics, facts.content[0])
        if preview_box is None or export_box is None:
            continue
        if _rect_crowds(preview_box, occupied_preview, _LABEL_CROWD_GAP_PX) or _rect_crowds(
            export_box, occupied_export, _LABEL_CROWD_GAP_PX
        ):
            laid_lines[index] = replace(line, hide_label=True)
            continue
        occupied_preview.append(preview_box)
        occupied_export.append(export_box)
    return replace(facts, lines=tuple(laid_lines))


def _painted_place_name_box(place: SheetPlace, metrics: QFontMetrics) -> QRectF | None:
    """地名在成品上实际占用的字框。"""
    if place.hide_name or not place.name:
        return None
    origin_x, origin_y = (
        place.name_at if place.name_at is not None else (place.x + PLACE_SIZE / 2, place.y)
    )
    return QRectF(
        origin_x,
        origin_y - metrics.ascent(),
        float(metrics.horizontalAdvance(place.name)),
        float(metrics.height()),
    )


def _line_name_origin_x(
    line: SheetPolyline,
    metrics: QFontMetrics,
    content_left: float,
) -> float | None:
    """线路名左缘。默认在锚点左侧，越出线路区时贴回内侧。"""
    if line.hide_label or not line.label or line.label_at is None:
        return None
    width = float(metrics.horizontalAdvance(line.label))
    x = line.label_at[0] - width - _LINE_LABEL_GAP
    return max(float(content_left) + 2.0, x)


def _preview_line_name_box(
    line: SheetPolyline,
    metrics: QFontMetrics,
    content_left: float,
) -> QRectF | None:
    """预览里线路名占用的字框。"""
    origin_x = _line_name_origin_x(line, metrics, content_left)
    if origin_x is None or line.label_at is None:
        return None
    width = float(metrics.horizontalAdvance(line.label))
    height = float(metrics.height())
    return QRectF(origin_x, line.label_at[1] - height * 0.35, width, height)


def _export_line_name_box(
    line: SheetPolyline,
    metrics: QFontMetrics,
    content_left: float,
) -> QRectF | None:
    """成品图上线路名占用的字框。"""
    origin_x = _line_name_origin_x(line, metrics, content_left)
    if origin_x is None or line.label_at is None:
        return None
    width = float(metrics.horizontalAdvance(line.label))
    height = float(metrics.height())
    top = line.label_at[1] - 5.0 - float(metrics.ascent())
    return QRectF(origin_x, top, width, height)


def _place_name_candidates(place: SheetPlace, width: float, height: float) -> list[QRectF]:
    """地名默认在符号右侧，重叠时再试左侧、上方、下方。"""
    gap = 4.0
    right = place.x + PLACE_SIZE / 2 + gap
    left = place.x - PLACE_SIZE / 2 - gap - width
    top = place.y - height - 2.0
    bottom = place.y + 2.0
    mid_y = place.y - height * 0.75
    return [
        QRectF(right, mid_y, width, height),
        QRectF(left, mid_y, width, height),
        QRectF(place.x - width / 2, top, width, height),
        QRectF(place.x - width / 2, bottom, width, height),
        QRectF(right, top, width, height),
        QRectF(right, bottom, width, height),
    ]


def _line_name_box(
    anchor: tuple[float, float],
    width: float,
    height: float,
    content_left: float,
) -> QRectF:
    """线路名写在锚点左侧。挨得太近时收起，不挪到旁边硬塞。"""
    x, y = anchor
    left = max(content_left + 2.0, x - width - _LINE_LABEL_GAP_PX)
    top = y - height * 0.35
    return QRectF(left, top, width, height)


def _line_label_rank(line: SheetPolyline) -> tuple[int, int, float]:
    """路名摆放次序：线路等级、是否带编号、可见长度。"""
    numbered = 0 if _NUMBERED_ROAD_NAME.match(line.label or "") else 1
    length = 0.0
    points = line.points
    for start, end in zip(points, points[1:]):
        length += math.hypot(end[0] - start[0], end[1] - start[1])
    return (_LINE_LABEL_PRIORITY.get(line.key, 9), numbered, -length)


def _rect_crowds(rect: QRectF, occupied: list[QRectF], gap: float) -> bool:
    """字框和已放名称是否重叠，或近到看起来挤在一起。"""
    padded = rect.adjusted(-gap, -gap, gap, gap)
    return any(padded.intersects(other) for other in occupied)


def _first_free_rect(
    candidates: list[QRectF],
    occupied: list[QRectF],
    *,
    gap: float = 0.0,
) -> QRectF | None:
    """第一个不和已放文字重叠、也不挤在一起的候选框。"""
    for rect in candidates:
        if not _rect_crowds(rect, occupied, gap):
            return rect
    return None


def _clip_segment(
    start: tuple[float, float],
    end: tuple[float, float],
    bounds: tuple[float, float, float, float],
) -> tuple[tuple[float, float], tuple[float, float]] | None:
    """Liang-Barsky：线段与轴对齐矩形求交。完全在外时返回 ``None``。"""
    min_x, min_y, max_x, max_y = bounds
    x1, y1 = start
    x2, y2 = end
    dx = x2 - x1
    dy = y2 - y1
    t0 = 0.0
    t1 = 1.0
    for edge, delta in (
        (-dx, x1 - min_x),
        (dx, max_x - x1),
        (-dy, y1 - min_y),
        (dy, max_y - y1),
    ):
        if abs(edge) < 1e-12:
            if delta < 0:
                return None
            continue
        ratio = delta / edge
        if edge < 0:
            if ratio > t1:
                return None
            if ratio > t0:
                t0 = ratio
        else:
            if ratio < t0:
                return None
            if ratio < t1:
                t1 = ratio
    if t0 > t1:
        return None
    return (x1 + t0 * dx, y1 + t0 * dy), (x1 + t1 * dx, y1 + t1 * dy)


def _clip_segment_to_quad(
    start: tuple[float, float],
    end: tuple[float, float],
    quad: ViewportQuad,
) -> tuple[tuple[float, float], tuple[float, float]] | None:
    """线段与凸四边形求交。完全在外时返回 ``None``。"""
    x1, y1 = start
    x2, y2 = end
    dx = x2 - x1
    dy = y2 - y1
    t0 = 0.0
    t1 = 1.0
    count = len(quad)
    for index in range(count):
        ax, ay = quad[index]
        bx, by = quad[(index + 1) % count]
        edge_x = bx - ax
        edge_y = by - ay
        # 内侧法向：约定四角按顺或逆时针给出，用叉积判断边的内外。
        nx = -edge_y
        ny = edge_x
        if _quad_signed_area(quad) < 0:
            nx = -nx
            ny = -ny
        denom = nx * dx + ny * dy
        dist = nx * (x1 - ax) + ny * (y1 - ay)
        if abs(denom) < 1e-12:
            if dist < 0:
                return None
            continue
        ratio = -dist / denom
        if denom > 0:
            # 朝内侧走：交点是进入四边形的位置。
            if ratio > t1:
                return None
            if ratio > t0:
                t0 = ratio
        else:
            # 朝外侧走：交点是离开四边形的位置。
            if ratio < t0:
                return None
            if ratio < t1:
                t1 = ratio
    if t0 > t1:
        return None
    return (x1 + t0 * dx, y1 + t0 * dy), (x1 + t1 * dx, y1 + t1 * dy)


def _quad_signed_area(quad: ViewportQuad) -> float:
    """四角的有向面积。正值表示逆时针。"""
    area = 0.0
    count = len(quad)
    for index in range(count):
        x1, y1 = quad[index]
        x2, y2 = quad[(index + 1) % count]
        area += x1 * y2 - x2 * y1
    return area / 2.0


def _point_in_quad(x: float, y: float, quad: ViewportQuad) -> bool:
    """点是否落在凸四边形内，边上算在内。"""
    sign = 0
    count = len(quad)
    for index in range(count):
        x1, y1 = quad[index]
        x2, y2 = quad[(index + 1) % count]
        cross = (x2 - x1) * (y - y1) - (y2 - y1) * (x - x1)
        if abs(cross) <= 1e-6:
            continue
        current = 1 if cross > 0 else -1
        if sign == 0:
            sign = current
        elif current != sign:
            return False
    return True


def _point_in_bounds(x: float, y: float, bounds: tuple[float, float, float, float]) -> bool:
    min_x, min_y, max_x, max_y = bounds
    return min_x <= x <= max_x and min_y <= y <= max_y


def _point_in_viewport(x: float, y: float, options: ExportOptions) -> bool:
    """点是否落在这次框选里。有斜框时按四角判断。"""
    quad = _viewport_quad(options)
    if quad is None:
        return True
    if options.viewport_quad:
        return _point_in_quad(x, y, quad)
    assert options.viewport is not None
    return _point_in_bounds(x, y, options.viewport)


def _shape_bounds(polys: list[QPolygonF], points: list[QPointF]) -> tuple[float, float, float, float] | None:
    """合并折线点与外接矩形中心，得到整个要素的世界包围盒。"""
    min_x = min_y = max_x = max_y = None
    for polygon in polys:
        for index in range(polygon.count()):
            point = polygon.at(index)
            if min_x is None:
                min_x = max_x = point.x()
                min_y = max_y = point.y()
            else:
                min_x = min(min_x, point.x())
                max_x = max(max_x, point.x())
                min_y = min(min_y, point.y())
                max_y = max(max_y, point.y())
    for point in points:
        if min_x is None:
            min_x = max_x = point.x()
            min_y = max_y = point.y()
        else:
            min_x = min(min_x, point.x())
            max_x = max(max_x, point.x())
            min_y = min(min_y, point.y())
            max_y = max(max_y, point.y())
    if min_x is None or min_y is None or max_x is None or max_y is None:
        return None
    return min_x, min_y, max_x, max_y


def _project_features(document: MapDocument | None, projector: WebMercatorProjector) -> list[_Shape]:
    """投影项目要素。颜色按文件夹序号循环取，与预览画布一致。"""
    if document is None:
        return []
    folders: list[str] = []
    for feature in document.features:
        key = feature.folder or feature.id
        if key not in folders:
            folders.append(key)
    palette = {key: folder_color(index) for index, key in enumerate(folders)}

    shapes: list[_Shape] = []
    for feature in document.features:
        shape = _project_feature(feature, projector, palette[feature.folder or feature.id])
        if shape is not None:
            shapes.append(shape)
    return shapes


def _line_label_anchor(polys: list[tuple[QPolygonF, bool]]) -> QPointF | None:
    """名字放在最长一段线的中点。只有点、没有线时不标。"""
    best: QPointF | None = None
    best_length = -1.0
    for polygon, _closed in polys:
        count = polygon.count()
        for index in range(count - 1):
            start = polygon.at(index)
            end = polygon.at(index + 1)
            length = math.hypot(end.x() - start.x(), end.y() - start.y())
            if length > best_length:
                best_length = length
                best = QPointF((start.x() + end.x()) / 2, (start.y() + end.y()) / 2)
    return best


def _is_main_line_name(name: str) -> bool:
    """线上要标的名字。占位符、纯编号和隧道名不算。"""
    text = name.strip()
    if not text or _PLACEHOLDER_NAME.match(text) is not None:
        return False
    # 隧道路段在 OSM 里常单独命名，标出来会铺满「某某隧道」。
    if "隧道" in text:
        return False
    # 塔基在奥维里常画成小闭合环，名字是「塔基_12」。逐个写出来会铺满整张施工图。
    if text.startswith("塔基"):
        return False
    return True


def _context_line_label(feature: ContextFeature, *, draw_labels: bool = True) -> str:
    """周边线要不要写名称。隧道段即使名字里没写「隧道」也不标。"""
    if not draw_labels or feature.tunnel:
        return ""
    if not _is_main_line_name(feature.name):
        return ""
    return feature.name.strip()


def _name_visibility(options: ExportOptions) -> NameVisibility:
    """这次导出要遵守的名称显隐。旧的总开关关掉时，所有名字都不画。"""
    visibility = NameVisibility(options.hidden_name_keys)
    if options.draw_feature_labels:
        return visibility
    return visibility.conceal(KEY_MASTER)


def _project_feature(feature: MapFeature, projector: WebMercatorProjector, fallback: QColor) -> _Shape | None:
    """投影单个项目要素，带上文件里声明的样式。"""
    color, width = _feature_style(feature, fallback)
    polys: list[tuple[QPolygonF, bool]] = []
    points: list[QPointF] = []
    for part in feature.parts:
        if part.kind is GeometryKind.POINT:
            for lon, lat in part.vertices:
                x, y = projector.project_one(lon, lat)
                points.append(QPointF(x, y))
            continue
        projected = _project_part(part, projector, deviation=0.0)
        if projected is not None:
            polys.append(projected)
    bounds = _shape_bounds([poly for poly, _closed in polys], points)
    if bounds is None:
        return None
    anchor = _line_label_anchor(polys)
    return _Shape(
        parts=polys,
        points=points,
        color=color,
        width=width,
        label=feature.name if anchor is not None else "",
        label_anchor=anchor,
        bounds=bounds,
        folder=feature.folder,
        feature_id=feature.id,
    )


def _feature_style(feature: MapFeature, fallback: QColor) -> tuple[QColor, float]:
    """要素实际使用的颜色与线宽。文件声明了 ``LineStyle`` 就照它画。"""
    style = feature.style
    if style is None or style.is_empty:
        return fallback, DEFAULT_LINE_WIDTH
    color = QColor(style.color)
    color.setAlphaF(max(0.0, min(1.0, style.opacity)))
    width = DEFAULT_LINE_WIDTH if style.width is None else min(
        max(style.width, MIN_LINE_WIDTH), MAX_LINE_WIDTH
    )
    # 奥维路径常见宽 1。成品图上至少画到 2.4，避免卫星底图上看不见连线。
    if any(part.kind is not GeometryKind.POINT for part in feature.parts):
        width = max(width, 2.4)
    return color, width


def _project_context(context: ContextBundle | None, projector: WebMercatorProjector) -> list[_ContextLayer]:
    """按类别投影上下文要素。样式全部来自 :func:`category_spec`。"""
    if context is None or context.is_empty:
        return []
    layers: list[_ContextLayer] = []
    for category in context.present_categories():
        spec = category_spec(category)
        shapes: list[_Shape] = []
        for feature in context.features:
            if feature.category is not category:
                continue
            shape = _project_context_feature(feature, projector, spec.color)
            if shape is not None:
                shapes.append(shape)
        if shapes:
            layers.append(_ContextLayer(category=category, shapes=shapes))
    return layers


def _project_context_feature(feature: ContextFeature, projector: WebMercatorProjector, color: str) -> _Shape | None:
    """投影单个上下文要素。"""
    spec = category_spec(feature.category)
    polys: list[tuple[QPolygonF, bool]] = []
    points: list[QPointF] = []
    for part in feature.parts:
        if part.kind is GeometryKind.POINT:
            for lon, lat in part.vertices:
                x, y = projector.project_one(lon, lat)
                points.append(QPointF(x, y))
            continue
        projected = _project_part(part, projector, deviation=0.0)
        if projected is not None:
            polys.append(projected)
    bounds = _shape_bounds([poly for poly, _closed in polys], points)
    if bounds is None:
        return None
    anchor_lonlat = feature.label_anchor
    anchor = None
    if anchor_lonlat is not None:
        x, y = projector.project_one(*anchor_lonlat)
        anchor = QPointF(x, y)
    return _Shape(
        parts=polys,
        points=points,
        color=QColor(color),
        width=spec.width,
        label=feature.name,
        label_anchor=anchor,
        bounds=bounds,
        category=feature.category,
    )


def _merge_bounds(bounds_list: list[tuple[float, float, float, float] | None]) -> tuple[float, float, float, float] | None:
    """合并若干包围盒。全为空时返回 ``None``。"""
    min_x = min_y = max_x = max_y = None
    for item in bounds_list:
        if item is None:
            continue
        left, bottom, right, top = item
        if min_x is None:
            min_x, min_y, max_x, max_y = left, bottom, right, top
            continue
        min_x = min(min_x, left)
        min_y = min(min_y, bottom)
        max_x = max(max_x, right)
        max_y = max(max_y, top)
    if min_x is None or min_y is None or max_x is None or max_y is None:
        return None
    return min_x, min_y, max_x, max_y


def _build_view(bounds: tuple[float, float, float, float], options: ExportOptions, frame: SheetFrame) -> _View:
    """
    按要素范围与内框比例算出绘制窗口。

    给了 ``options.viewport`` 时以它为准——用户在画布上框选的区域就是导出范围。
    单点要素的包围盒宽高为 0，直接按 1e-6 除会得到天文数字的比例，
    所有坐标溢出。退化时给一个约 1 公里的窗口，效果是"以该点为中心的街区图"。
    """
    rotation = float(options.map_rotation)
    if options.viewport_quad:
        center_x, center_y, span_x, span_y = _quad_span(options.viewport_quad, rotation)
        padding = 0.0
    else:
        min_x, min_y, max_x, max_y = options.viewport if options.viewport is not None else bounds
        span_x = max(max_x - min_x, 0.0)
        span_y = max(max_y - min_y, 0.0)
        center_x = (min_x + max_x) / 2
        center_y = (min_y + max_y) / 2
        padding = max(0.0, min(options.padding_ratio, 0.4))
        if options.viewport is not None:
            # 框选已经是用户要的范围。比例不合时上下或左右留白，不把框外的地再扩进来。
            padding = 0.0
        cos_r = abs(math.cos(rotation))
        sin_r = abs(math.sin(rotation))
        span_x, span_y = (
            cos_r * span_x + sin_r * span_y,
            sin_r * span_x + cos_r * span_y,
        )
    # 只有单点或几乎没有宽度时才撑开。框选的真实范围按原样出图。
    if span_x < 1.0 and span_y < 1.0:
        span_x = 1_000.0
        span_y = 1_000.0
    else:
        span_x = max(span_x, 1.0)
        span_y = max(span_y, 1.0)

    usable_w = max(frame.content_width, 1)
    usable_h = max(frame.content_height, 1)
    scale = min(usable_w * (1 - padding) / span_x, usable_h * (1 - padding) / span_y)
    scale = max(scale, 1e-9)
    return _View(
        center_x=center_x,
        center_y=center_y,
        scale=scale,
        origin_x=frame.left + frame.content_width / 2,
        origin_y=frame.top + frame.content_height / 2,
        content_width=frame.content_width,
        content_height=frame.content_height,
        rotation=rotation,
    )


def _quad_span(
    quad: ViewportQuad,
    rotation: float,
) -> tuple[float, float, float, float]:
    """斜框在当前旋转视图里的中心和宽高。屏幕上的正框放平后应仍是正的。"""
    center_x = sum(point[0] for point in quad) / len(quad)
    center_y = sum(point[1] for point in quad) / len(quad)
    cos_r = math.cos(rotation)
    sin_r = math.sin(rotation)
    rxs: list[float] = []
    rys: list[float] = []
    for x, y in quad:
        dx = x - center_x
        dy = y - center_y
        rxs.append(cos_r * dx - sin_r * dy)
        rys.append(sin_r * dx + cos_r * dy)
    return center_x, center_y, max(rxs) - min(rxs), max(rys) - min(rys)


# --------------------------------------------------------------- 绘制


def _paint_basemap(
    painter: QPainter,
    view: _View,
    options: ExportOptions,
    warnings: list[str],
    *,
    should_stop=None,
    on_progress=None,
) -> tuple[int, int, bool]:
    """
    铺底图瓦片。

    返回 ``(画的张数, 级别, 是否完全拿不到)``。级别会随需要的张数自动下调：
    要素范围太大时，宁可糊一点也要保证整幅图都被覆盖，不能出现只有中间有图的半张纸。
    """
    if options.basemap is None:
        return 0, 0, False

    bounds = view.visible_bounds()
    source = options.basemap
    desired = zoom_for_scale(view.scale)
    ceiling = min(options.max_zoom, source.max_zoom)

    zoom = max(_MIN_ZOOM, min(desired, ceiling))
    keys: list[tuple[int, int, int]] = []
    while zoom >= _MIN_ZOOM:
        try:
            keys = covering_tile_keys(
                bounds,
                zoom,
                limit=_MAX_TILE_COUNT,
                gcj_grid=source.grid.needs_correction,
            )
            break
        except ValueError:
            zoom -= 1
    if not keys:
        warnings.append("导出范围过大，底图级别无法确定，已跳过底图。")
        return 0, 0, True

    if zoom < min(desired, ceiling):
        warnings.append(f"底图级别从 z{min(desired, ceiling)} 降到 z{zoom}，以覆盖整个导出范围。")

    # 底图一律在**屏幕坐标系**下绘制：先清空变换，让每张瓦片的仿射从单位矩阵算起。
    # 这样贴完瓦片不必担心变换残留，也不会因为外层将来引入缩放而画歪。
    painter.save()
    try:
        painter.resetTransform()

        fetcher = TileFetcher(source, allow_network=options.allow_network)
        tiles = fetcher.load(keys, should_stop=should_stop, on_progress=on_progress)
        for key, image in tiles.items():
            _paint_tile(painter, view, source, key, image)

        if options.overlay is not None:
            overlay_fetcher = TileFetcher(options.overlay, allow_network=options.allow_network)
            overlay_keys = [(zoom, tx, ty) for zoom, tx, ty in keys if zoom <= options.overlay.max_zoom]
            overlay_tiles = overlay_fetcher.load(
                overlay_keys,
                should_stop=should_stop,
                on_progress=on_progress,
            )
            painter.save()
            try:
                painter.setOpacity(options.overlay.opacity)
                for key, image in overlay_tiles.items():
                    _paint_tile(painter, view, options.overlay, key, image)
            finally:
                painter.restore()
    finally:
        painter.restore()

    missing_count = len(keys) - len(tiles)
    if missing_count == len(keys):
        warnings.append("底图一张都没取到，导出图只有要素和周边信息。")
        return len(tiles), zoom, True
    if missing_count:
        # 只缺一部分是最坏的情况：图能出，但某个角落是空白的。
        # 不报出来，用户会以为那是水面或空地。
        ratio = missing_count / len(keys)
        reason = "无网络且磁盘没有缓存" if not options.allow_network else "下载失败"
        warnings.append(
            f"底图有 {missing_count}/{len(keys)} 张瓦片缺失（{ratio:.0%}，{reason}），"
            "图上会出现空白区域。联网后重新导出即可补齐。"
        )
    return len(tiles), zoom, False


def _paint_tile(
    painter: QPainter,
    view: _View,
    source: TileSource,
    key: tuple[int, int, int],
    image: QImage,
) -> None:
    """
    贴一张瓦片。

    ``WGS84`` 网格的瓦片是轴对齐矩形，直接算像素矩形贴上去。
    ``GCJ02`` 网格的瓦片在纠偏后不再是矩形，需要求四角对应的屏幕位置，
    再用 ``quadToQuad`` 解仿射——误差实测小于半个像素。
    """
    zoom, tx, ty = key
    bounds = view.visible_bounds()
    if not source.grid.needs_correction and abs(view.rotation) < 1e-9:
        # 瓦片矩形是相对内框左上角的。内框并不从整张图的 (0, 0) 开始。
        left, top, width, height = tile_pixel_rect(
            tx,
            ty,
            zoom,
            bounds,
            (view.content_width, view.content_height),
        )
        origin_x, origin_y = view.content_origin()
        # 直接让 painter 把 256×256 的瓦片缩放铺到目标矩形。自己先 scaled() 一遍
        # 等于做两次插值（先失真一次再缩放一次），还多占一份整图大小的内存。
        painter.drawImage(QRectF(origin_x + left, origin_y + top, width, height), image)
        return

    world_quad = _tile_world_quad(tx, ty, zoom, source.grid)
    source_polygon = QPolygonF(
        [
            QPointF(0.0, 0.0),
            QPointF(float(TILE_PIXELS), 0.0),
            QPointF(float(TILE_PIXELS), float(TILE_PIXELS)),
            QPointF(0.0, float(TILE_PIXELS)),
        ]
    )
    target_polygon = QPolygonF([view.to_pixel(x, y) for x, y in world_quad])
    mapped = QTransform()
    if not QTransform.quadToQuad(source_polygon, target_polygon, mapped):
        return
    painter.save()
    painter.setTransform(mapped * painter.transform(), combine=True)
    painter.drawImage(QPointF(0.0, 0.0), image)
    painter.restore()


def _tile_world_quad(tx: int, ty: int, zoom: int, grid: TileGrid) -> tuple[tuple[float, float], ...]:
    """
    瓦片四角在 WGS84 墨卡托中的位置。

    直接转发瓦片层的实现，保证预览与导出用的是同一套纠偏逻辑——
    两处各写一遍，早晚会有一个漏改。
    """
    from fx.features.map.drawing.tile_geometry import tile_world_quad

    return tile_world_quad(tx, ty, zoom, grid)


def _collect_facts(
    feature_shapes: list[_Shape],
    context: ContextBundle | None,
    projector: WebMercatorProjector,
    view: _View,
    options: ExportOptions,
    frame: SheetFrame,
) -> SheetFacts:
    """把线路和地名投到当前图像素上。预览拿这份数据建对象，不把它烘进底图。"""
    sheet_view = SheetView(
        view.center_x,
        view.center_y,
        view.scale,
        view.origin_x,
        view.origin_y,
        rotation=view.rotation,
    )
    lines: list[SheetPolyline] = []
    for shape in feature_shapes:
        key = feature_style_key(shape.folder, shape.label)
        label = shape.label if _is_main_line_name(shape.label) else ""
        first_index: int | None = None
        gathered: list[tuple[float, float]] = []
        for polygon, _closed in shape.parts:
            world = [(polygon.at(index).x(), polygon.at(index).y()) for index in range(polygon.count())]
            pieces = clip_polyline_to_viewport(world, options)
            for piece in pieces:
                points = tuple(
                    (pixel.x(), pixel.y())
                    for pixel in (view.to_pixel(x, y) for x, y in piece)
                )
                if len(points) < 2:
                    continue
                if first_index is None:
                    first_index = len(lines)
                lines.append(
                    SheetPolyline(
                        key,
                        points,
                        feature_id=_polyline_feature_id(sheet_view, key, "", points),
                        source_id=shape.feature_id,
                    )
                )
                gathered.extend(points)
        if label and first_index is not None:
            left = _leftmost_visible_point(tuple(gathered), frame)
            if left is not None:
                lines[first_index] = replace(
                    lines[first_index],
                    label=label,
                    label_at=left,
                    feature_id=_polyline_feature_id(sheet_view, key, label, lines[first_index].points),
                    source_id=shape.feature_id,
                )
    chosen: dict[tuple[str, str], tuple[float, int, tuple[float, float]]] = {}
    if context is not None:
        for feature in context.features:
            key = category_line_key(feature.category)
            if key is None:
                continue
            name = _context_line_label(feature, draw_labels=True)
            for part in feature.parts:
                if part.kind is GeometryKind.POINT:
                    continue
                projected = _project_part(part, projector, deviation=0.0)
                if projected is None:
                    continue
                world = [
                    (projected[0].at(index).x(), projected[0].at(index).y())
                    for index in range(projected[0].count())
                ]
                pieces = clip_polyline_to_viewport(world, options)
                for piece in pieces:
                    points = tuple(
                        (pixel.x(), pixel.y())
                        for pixel in (view.to_pixel(x, y) for x, y in piece)
                    )
                    if len(points) < 2:
                        continue
                    index = len(lines)
                    lines.append(
                        SheetPolyline(
                            key,
                            points,
                            dashed=False,
                            feature_id=_polyline_feature_id(sheet_view, key, "", points),
                        )
                    )
                    left = _leftmost_visible_point(points, frame)
                    if not name or left is None:
                        continue
                    slot = chosen.get((key, name))
                    if slot is None or left[0] < slot[0]:
                        chosen[(key, name)] = (left[0], index, left)
        for (_key, name), (_x, index, left) in chosen.items():
            lines[index] = replace(
                lines[index],
                label=name,
                label_at=left,
                feature_id=_polyline_feature_id(sheet_view, lines[index].key, name, lines[index].points),
            )
    places = _collect_places(context, projector, view, options, sheet_view)
    facts = SheetFacts(
        width=options.width,
        height=options.height,
        content=(float(frame.left), float(frame.top), float(frame.content_width), float(frame.content_height)),
        view=sheet_view,
        lines=tuple(lines),
        places=places,
    )
    include_place, include_place_name, include_line_label = _label_layout_filters(options)
    return layout_sheet_labels(
        facts,
        options.font_family,
        reserved=_pin_label_boxes(view, options),
        include_place=include_place,
        include_place_name=include_place_name,
        include_line_label=include_line_label,
    )


def _label_layout_filters(
    options: ExportOptions,
) -> tuple[
    Callable[[SheetPlace], bool],
    Callable[[SheetPlace], bool],
    Callable[[SheetPolyline], bool],
]:
    """这次出图真正会画出来的地名和路名。没画的不参加拥挤避让。"""
    cells = legend_cells_or_default(decode_legend_cells(options.legend_cells))
    visible_lines = normalize_visible_line_keys(options.visible_line_keys, cells)
    visible_places = normalize_visible_place_keys(options.visible_place_keys)
    hidden = set(options.hidden_feature_ids)
    names = _name_visibility(options)

    def include_place(place: SheetPlace) -> bool:
        if place.feature_id and place.feature_id in hidden:
            return False
        return not place.level or place.level in visible_places

    def include_place_name(place: SheetPlace) -> bool:
        return include_place(place) and names.place_name_visible(place.level)

    def include_line_label(line: SheetPolyline) -> bool:
        if line.feature_id and line.feature_id in hidden:
            return False
        if line.feature_id and f"label|{line.feature_id}" in hidden:
            return False
        if line.key not in visible_lines:
            return False
        return names.line_name_visible(line.key, feature_id=line.source_id)

    return include_place, include_place_name, include_line_label


def _pin_label_boxes(view: _View, options: ExportOptions) -> tuple[QRectF, ...]:
    """设施图标和名称占用的框。地名避让时先把这些位置让出来。"""
    annotations = options.annotations
    if annotations is None or not annotations.pins:
        return ()
    library = options.symbols if options.symbols is not None else default_symbol_library()
    scale = _annotation_scale_hint(options)
    visibility = _name_visibility(options)
    font = QFont(options.font_family)
    boxes: list[QRectF] = []
    for pin in annotations.pins:
        pixel = _world_point(view, pin.lon, pin.lat)
        if pixel is None:
            continue
        symbol = library.fallback(pin.symbol_key)
        size = float(symbol.size_px) * scale
        boxes.append(QRectF(pixel.x() - size / 2, pixel.y() - size / 2, size, size))
        if not visibility.pin_name_visible(pin.id, show_label=pin.show_label) or not pin.label:
            continue
        font.setPixelSize(int(max(9, min(18, size * 0.42))))
        metrics = QFontMetrics(font)
        width = float(metrics.horizontalAdvance(pin.label))
        height = float(metrics.height())
        boxes.append(
            QRectF(
                pixel.x() - width / 2,
                pixel.y() + size / 2 + 4.0,
                width,
                height,
            )
        )
    return tuple(boxes)


def _polyline_feature_id(
    sheet_view: SheetView,
    key: str,
    label: str,
    points: tuple[tuple[float, float], ...],
) -> str:
    """图像素折线 → 经纬度身份。预览与导出图宽不同也能对上。"""
    first = sheet_view.pixel_to_lonlat(*points[0])
    last = sheet_view.pixel_to_lonlat(*points[-1])
    return line_feature_id(key, label, first, last, len(points))


def _pixel_tuples(polygon: QPolygonF, view: _View) -> tuple[tuple[float, float], ...]:
    """世界坐标折线 → 图像素点列。"""
    points: list[tuple[float, float]] = []
    for index in range(polygon.count()):
        pixel = view.to_pixel(polygon.at(index).x(), polygon.at(index).y())
        points.append((pixel.x(), pixel.y()))
    return tuple(points)


def _leftmost_visible_point(
    points: tuple[tuple[float, float], ...],
    frame: SheetFrame,
) -> tuple[float, float] | None:
    """
    落在线路区域内、最靠左的顶点。

    名称默认贴在线的左侧，避免都堆在中段互相压住。
    """
    best: tuple[float, float] | None = None
    for point in points:
        if not _inside_content(frame, point):
            continue
        if best is None or point[0] < best[0]:
            best = point
    return best


def _inside_content(frame: SheetFrame, point: tuple[float, float]) -> bool:
    """点是否落在线路区域内。留白里的名称会被图名和说明盖住。"""
    x, y = point
    return (
        frame.left <= x <= frame.left + frame.content_width
        and frame.top <= y <= frame.top + frame.content_height
    )


def _collect_places(
    context: ContextBundle | None,
    projector: WebMercatorProjector,
    view: _View,
    options: ExportOptions,
    sheet_view: SheetView,
) -> tuple[SheetPlace, ...]:
    """市、县和乡镇、地名。坐标来自数据，符号按 ``place`` 标签选。"""
    if context is None:
        return ()
    places: list[SheetPlace] = []
    for feature in context.features:
        kind = place_mark_kind(feature.category, feature.place)
        level = place_level(feature.category, feature.place)
        anchor = feature.label_anchor
        if kind is None or anchor is None:
            continue
        if not (feature.name or "").strip():
            continue
        mercator_x, mercator_y = projector.project_one(*anchor)
        if not _point_in_viewport(mercator_x, mercator_y, options):
            continue
        pixel = view.to_pixel(mercator_x, mercator_y)
        if not (0.0 <= pixel.x() <= options.width and 0.0 <= pixel.y() <= options.height):
            continue
        lon, lat = sheet_view.pixel_to_lonlat(pixel.x(), pixel.y())
        places.append(
            SheetPlace(
                kind,
                pixel.x(),
                pixel.y(),
                feature.name,
                feature_id=place_feature_id(kind, feature.name, lon, lat),
                level=level or "",
            )
        )
    return tuple(places)


def _paint_sheet_vectors(painter: QPainter, facts: SheetFacts, options: ExportOptions) -> None:
    """按图例样式画线路和地名。位置用事实几何，颜色和线宽用用户改过的值。"""
    cells = legend_cells_or_default(decode_legend_cells(options.legend_cells))
    styles = resolved_line_styles(options.line_styles, cells)
    visible = normalize_visible_line_keys(options.visible_line_keys, cells)
    hidden = set(options.hidden_feature_ids)
    painter.save()
    painter.setBrush(Qt.BrushStyle.NoBrush)
    for line in facts.lines:
        if line.feature_id and line.feature_id in hidden:
            continue
        if line.key not in visible:
            continue
        color, width = styles.get(line.key, ("#333333", 1.5))
        pen = QPen(QColor(color), max(width, 0.6))
        pen.setCapStyle(Qt.PenCapStyle.RoundCap)
        pen.setJoinStyle(Qt.PenJoinStyle.RoundJoin)
        if line.dashed:
            pen.setStyle(Qt.PenStyle.DashLine)
            pen.setDashPattern([4.0, 3.0])
        painter.setPen(pen)
        polyline = QPolygonF([QPointF(x, y) for x, y in line.points])
        painter.drawPolyline(polyline)
        if line.key == "railway":
            _paint_railway_sleepers(painter, line.points, color, width)
    painter.restore()

    names = _name_visibility(options)
    painter.save()
    font = QFont(options.font_family)
    font.setPixelSize(14)
    font.setBold(False)
    painter.setFont(font)
    moved = {
        (key, text): (lon, lat)
        for key, text, lon, lat in options.line_label_pos
        if key and text
    }
    for line in facts.lines:
        if line.feature_id and line.feature_id in hidden:
            continue
        if line.feature_id and f"label|{line.feature_id}" in hidden:
            continue
        if line.key not in visible:
            continue
        if not names.line_name_visible(line.key, feature_id=line.source_id):
            continue
        if line.hide_label or not line.label or line.label_at is None:
            continue
        override = moved.get((line.key, line.label))
        if override is not None:
            x, y = facts.view.lonlat_to_pixel(*override)
            _draw_text_with_halo(painter, QPointF(x, y), line.label, LABEL_COLOR, left_aligned=False)
        else:
            _draw_text_with_halo(
                painter,
                QPointF(*line.label_at),
                line.label,
                LABEL_COLOR,
                left_aligned=True,
                content_left=facts.content[0],
            )
    painter.restore()

    icons = _icon_map(options)
    visible_places = normalize_visible_place_keys(options.visible_place_keys)
    painter.save()
    for place in facts.places:
        if place.feature_id and place.feature_id in hidden:
            continue
        if place.level and place.level not in visible_places:
            continue
        _paint_place_mark(
            painter,
            place,
            options.font_family,
            icons,
            show_name=names.place_name_visible(place.level) and not place.hide_name,
        )
    painter.restore()


def _icon_map(options: ExportOptions) -> dict[str, str]:
    """
    符号名 → 自定义图标路径。

    图例选项优先。没单独改过的设施，沿用符号库里同一 key 的图片，
    这样拖上图的图钉和图例格子是同一张图。
    """
    icons = {kind: path for kind, path in options.legend_icons if kind and path}
    library = options.symbols if options.symbols is not None else default_symbol_library()
    for symbol in library.all_symbols():
        path = symbol.image_path or ""
        if path and symbol.key not in icons:
            icons[symbol.key] = path
    return icons


def _paint_custom_icon(painter: QPainter, kind: str, rect: QRectF, icons: dict[str, str]) -> bool:
    """有自定义图片时按格子画进去。没有或读失败时返回 ``False``，调用方改画内置图形。"""
    path = icons.get(kind, "")
    if not path:
        return False
    image = QImage(path)
    if image.isNull():
        return False
    fitted = image.scaled(
        max(1, int(rect.width())),
        max(1, int(rect.height())),
        Qt.AspectRatioMode.KeepAspectRatio,
        Qt.TransformationMode.SmoothTransformation,
    )
    x = rect.left() + (rect.width() - fitted.width()) / 2
    y = rect.top() + (rect.height() - fitted.height()) / 2
    painter.drawImage(QPointF(x, y), fitted)
    return True


def _paint_railway_sleepers(
    painter: QPainter,
    points: tuple[tuple[float, float], ...],
    color: str,
    width: float,
) -> None:
    """沿铁路画枕木短横，形成常见的铁路符号线。"""
    if len(points) < 2:
        return
    spacing = 9.0
    tick = max(3.0, width * 2.2)
    painter.setPen(QPen(QColor(color), max(0.8, width * 0.7)))
    carried = 0.0
    for start, end in zip(points, points[1:]):
        dx = end[0] - start[0]
        dy = end[1] - start[1]
        length = math.hypot(dx, dy)
        if length < 1e-6:
            continue
        ux, uy = dx / length, dy / length
        px, py = -uy, ux
        distance = spacing - carried
        while distance <= length:
            x = start[0] + ux * distance
            y = start[1] + uy * distance
            painter.drawLine(
                QPointF(x - px * tick, y - py * tick),
                QPointF(x + px * tick, y + py * tick),
            )
            distance += spacing
        carried = length - (distance - spacing)


def _paint_place_mark(
    painter: QPainter,
    place: SheetPlace,
    font_family: str,
    icons: dict[str, str],
    *,
    show_name: bool = True,
) -> None:
    """在地名的真实坐标上画图例符号和名字。"""
    rect = QRectF(place.x - PLACE_SIZE / 2, place.y - PLACE_SIZE / 2, PLACE_SIZE, PLACE_SIZE)
    painter.save()
    if _paint_custom_icon(painter, place.kind, rect, icons):
        text_color = QColor("#222222")
    elif place.kind == "star":
        color = QColor("#d23b3b")
        for path, fill, outlined in icon_geometry("star", rect, color):
            if outlined:
                painter.setPen(QPen(fill.darker(150), 0.8))
            else:
                painter.setPen(Qt.PenStyle.NoPen)
            painter.setBrush(fill)
            painter.drawPath(path)
        text_color = color
    else:
        painter.setPen(QPen(QColor("#222222"), 1.6))
        painter.setBrush(Qt.BrushStyle.NoBrush)
        painter.drawEllipse(rect.adjusted(2, 2, -2, -2))
        text_color = QColor("#222222")
    painter.restore()
    if not show_name or not place.name:
        return
    font = QFont(font_family)
    font.setPixelSize(13)
    painter.setFont(font)
    origin = (
        QPointF(*place.name_at)
        if place.name_at is not None
        else QPointF(place.x + PLACE_SIZE / 2, place.y)
    )
    _draw_text_with_halo(painter, origin, place.name, text_color)


def _paint_placed_markers(painter: QPainter, view: _View, options: ExportOptions) -> None:
    """画用户拖上图的项目部、材料站、班组。坐标是经纬度，换算到当前图幅。"""
    if not options.placed_markers:
        return
    icons = _icon_map(options)
    cells = legend_cells_or_default(decode_legend_cells(options.legend_cells))
    painter.save()
    for kind, lon, lat in options.placed_markers:
        mercator_x, mercator_y = lonlat_to_mercator(lon, lat)
        point = view.to_pixel(mercator_x, mercator_y)
        rect = QRectF(point.x() - MARKER_SIZE / 2, point.y() - MARKER_SIZE / 2, MARKER_SIZE, MARKER_SIZE)
        if _paint_custom_icon(painter, kind, rect, icons):
            continue
        for path, fill, outlined in icon_geometry(
            marker_icon_name(kind),
            rect,
            QColor(marker_color(kind, cells)),
        ):
            if outlined:
                painter.setPen(QPen(fill.darker(150), max(rect.width() * 0.045, 0.6)))
            else:
                painter.setPen(Qt.PenStyle.NoPen)
            painter.setBrush(fill)
            painter.drawPath(path)
    painter.restore()


def _paint_free_texts(painter: QPainter, image: QImage, options: ExportOptions) -> None:
    """画用户添加的文字。位置是图幅比例，不跟线路走。"""
    if not options.free_texts:
        return
    painter.save()
    for item in options.free_texts:
        content = item.text
        if not content.strip():
            continue
        style = item.style
        font = QFont(style.family or options.font_family)
        font.setPixelSize(max(10, int(style.pixel_size)))
        font.setBold(bool(style.bold))
        font.setItalic(bool(style.italic))
        painter.setFont(font)
        painter.setPen(QColor(style.color))
        metrics = QFontMetrics(font)
        origin_x = item.x * image.width()
        origin_y = item.y * image.height()
        for index, line in enumerate(content.splitlines()):
            baseline = origin_y + metrics.ascent() + index * metrics.height()
            painter.drawText(QPointF(origin_x, baseline), line)
    painter.restore()


def _draw_text_with_halo(
    painter: QPainter,
    anchor: QPointF,
    text: str,
    color: QColor,
    *,
    left_aligned: bool = False,
    content_left: float | None = None,
) -> None:
    """白边再写彩色字。压在深色影像或密线路上也能读清。

    ``left_aligned`` 时文字画在锚点左侧（默认线路名）；否则 ``anchor`` 就是文字原点。
    若给了 ``content_left``，左侧放置不会越出线路区域，免得被裁掉。
    """
    if left_aligned:
        width = painter.fontMetrics().horizontalAdvance(text)
        x = anchor.x() - width - _LINE_LABEL_GAP
        if content_left is not None:
            x = max(float(content_left) + 2.0, x)
        origin = QPointF(x, anchor.y() - 5)
    else:
        origin = QPointF(anchor.x(), anchor.y())
    painter.setPen(HALO_COLOR)
    for dx, dy in ((-1, 0), (1, 0), (0, -1), (0, 1), (-1, -1), (1, 1), (-1, 1), (1, -1)):
        painter.drawText(origin + QPointF(dx, dy), text)
    painter.setPen(color)
    painter.drawText(origin, text)


def _count_categories(layers: list[_ContextLayer]) -> tuple[tuple[ContextCategory, int], ...]:
    """按声明顺序统计各类别数量。"""
    found = {layer.category: len(layer.shapes) for layer in layers}
    return tuple((category, found[category]) for category in ContextCategory if category in found)


# --------------------------------------------------------------- 标注层


def _paint_annotation_pins(painter: QPainter, view: _View, options: ExportOptions) -> None:
    """画跟着线路走的图钉。调用时画笔应已裁在内框里。"""
    annotations = options.annotations
    if annotations is None:
        return
    library = options.symbols if options.symbols is not None else default_symbol_library()
    paint_pins(
        painter,
        annotations.pins,
        library.fallback,
        lambda lon, lat: _world_point(view, lon, lat),
        scale_hint=_annotation_scale_hint(options),
        name_visibility=_name_visibility(options),
    )


def _paint_annotation_lines(painter: QPainter, view: _View, options: ExportOptions) -> None:
    """画用户在图上落的折线。调用时画笔应已裁在内框里。"""
    annotations = options.annotations
    if annotations is None or not annotations.lines:
        return
    paint_lines(
        painter,
        annotations.lines,
        lambda lon, lat: _world_point(view, lon, lat),
        scale_hint=_annotation_scale_hint(options),
        show_lengths=options.show_annotation_lengths,
    )


def _paint_annotation_texts(painter: QPainter, image: QImage, options: ExportOptions) -> list[QRectF]:
    """
    画贴在图边的说明框。

    下边留白够高，贴底的说明会落在线路下面，不压线。
    返回占用的矩形，供图例避让。
    """
    annotations = options.annotations
    if annotations is None:
        return []
    frame = QRectF(0, 0, image.width(), image.height())
    return paint_text_boxes(painter, annotations.texts, frame, scale_hint=_annotation_scale_hint(options))


def _paint_sheet_north_arrow(painter: QPainter, image: QImage, options: ExportOptions) -> None:
    """
    画图幅指北针。

    仅当图例表含「指北针」项时绘制（默认图例自带）；位置可拖，不在实时地图预览里出现。
    """
    cells = legend_cells_or_default(decode_legend_cells(options.legend_cells))
    if not legend_includes_north(cells):
        return
    from fx.features.map.infrastructure.map_annotations.model import NorthArrowSpec

    x, y = options.north_arrow_pos if options.north_arrow_pos is not None else (0.92, 0.08)
    frame = QRectF(0, 0, image.width(), image.height())
    paint_north_arrow(
        painter,
        NorthArrowSpec(x=x, y=y, size_px=56, visible=True),
        frame,
        map_rotation_rad=options.map_rotation,
        scale_hint=_annotation_scale_hint(options),
    )


def _annotation_scale_hint(options: ExportOptions) -> float:
    """
    标注的放大系数。

    基准取 1200 像素短边（与预览窗口常见的 900~1200 接近），按短边比例放大，
    并夹在 1.0~2.2 之间：太大图例会把图占满，太小又看不清。
    """
    short_side = min(options.width, options.height)
    return max(1.0, min(short_side / 1200.0, 2.2))


def _world_point(view: _View, lon: float, lat: float) -> QPointF | None:
    """经纬度 → 图幅像素。投影失败时返回 ``None``，调用方跳过这个图钉。"""
    try:
        x, y = _annotation_projector().project_one(lon, lat)
    except Exception:  # noqa: BLE001 - 单个坏坐标不该让整张图出不来
        logger.warning(f"标注坐标投影失败: ({lon}, {lat})")
        return None
    return view.to_pixel(x, y)


_annotation_projector_instance: WebMercatorProjector | None = None


def _annotation_projector() -> WebMercatorProjector:
    """
    标注专用投影器，按 WGS84 处理。

    标注坐标一律按 WGS84 存（写进 KML 时也是）。地图文件本身可能是 GCJ-02，
    但那是地图的问题，不是标注的问题：标注是用户在**看到正确位置之后**点的，
    点的时候就已经是屏幕上的正确位置，换算回经纬度就该是 WGS84。
    """
    global _annotation_projector_instance
    if _annotation_projector_instance is None:
        _annotation_projector_instance = WebMercatorProjector(SourceCrs.WGS84)
    return _annotation_projector_instance


# --------------------------------------------------------------- 图框装饰


def _type_scale(width: int) -> float:
    """字号随图宽放大。960 宽的预览是 1 倍，再宽不超过 1.35 倍。"""
    return min(1.35, max(1.0, width / 1400.0))


def _wrap_text(metrics: QFontMetrics, text: str, max_width: float) -> list[str]:
    """按字符宽度折行。中文没有空格，不能按单词切。"""
    lines: list[str] = []
    limit = max(8.0, max_width)
    for paragraph in text.splitlines():
        if not paragraph:
            lines.append("")
            continue
        current = ""
        for char in paragraph:
            trial = current + char
            if current and metrics.horizontalAdvance(trial) > limit:
                lines.append(current)
                current = char
            else:
                current = trial
        lines.append(current)
    return lines


@dataclass(frozen=True, slots=True)
class _LegendGeom:
    """图例表格的尺寸。画的时候从原点起笔，位置另算。"""

    symbol_col: float
    label_col: float
    title_height: float
    row_height: float
    pair: float
    box_width: float
    box_height: float
    rows: int
    margin: float


def _legend_geom(
    sheet_width: int,
    cells: tuple[LegendCell, ...] | list[LegendCell] | None = None,
) -> _LegendGeom:
    """按图宽算出图例格子。太宽时缩小，避免小图把表格画出纸外。"""
    active = legend_cells_or_default(cells)
    scale = _type_scale(sheet_width)
    symbol_col = 40.0 * scale
    label_col = 128.0 * scale
    title_height = 34.0 * scale
    row_height = 40.0 * scale
    margin = 22.0
    pair = symbol_col + label_col
    box_width = pair * _SHEET_LEGEND_COLUMNS
    available = sheet_width - margin * 2
    if box_width > available > 0:
        fit = available / box_width
        symbol_col *= fit
        label_col *= fit
        title_height *= fit
        row_height *= fit
        pair = symbol_col + label_col
        box_width = pair * _SHEET_LEGEND_COLUMNS
    rows = max(1, math.ceil(len(active) / _SHEET_LEGEND_COLUMNS))
    return _LegendGeom(
        symbol_col,
        label_col,
        title_height,
        row_height,
        pair,
        box_width,
        title_height + rows * row_height,
        rows,
        margin,
    )


def paint_legend_block(
    painter: QPainter,
    font_family: str,
    geom: _LegendGeom,
    styles: dict[str, tuple[str, float]] | None = None,
    icons: dict[str, str] | None = None,
    labels: dict[str, str] | None = None,
    cells: tuple[LegendCell, ...] | list[LegendCell] | None = None,
) -> None:
    """
    在当前原点画整张图例表。调用方负责平移到要放的位置。

    ``styles`` 是用户改过的线条颜色和线宽，``key -> (颜色, 线宽)``。
    ``labels`` 是非线条格子的自定义名称，``符号名 -> 显示名``。
    ``cells`` 是当前图例；空则用内置模板。
    """
    active = legend_cells_or_default(cells)
    left = 0.0
    top = 0.0
    symbol_col = geom.symbol_col
    label_col = geom.label_col
    title_height = geom.title_height
    row_height = geom.row_height
    pair = geom.pair
    box_width = geom.box_width
    box_height = geom.box_height
    rows = geom.rows
    painter.save()
    painter.setPen(Qt.PenStyle.NoPen)
    painter.setBrush(QColor("#ffffff"))
    painter.drawRect(QRectF(left, top, box_width, box_height))

    grid = QPen(_LEGEND_GRID_COLOR, 1.25)
    painter.setPen(grid)
    painter.setBrush(Qt.BrushStyle.NoBrush)
    painter.drawRect(QRectF(left + 0.5, top + 0.5, box_width - 1, box_height - 1))
    painter.drawLine(QPointF(left, top + title_height), QPointF(left + box_width, top + title_height))

    title_font = QFont(font_family)
    title_font.setPixelSize(max(12, round(title_height * 0.47)))
    title_font.setBold(True)
    painter.setFont(title_font)
    title_metrics = QFontMetrics(title_font)
    painter.setPen(QColor("#1a1a1a"))
    caption = "图 例"
    caption_width = title_metrics.horizontalAdvance(caption)
    painter.drawText(
        QPointF(left + (box_width - caption_width) / 2, top + (title_height + title_metrics.ascent()) / 2),
        caption,
    )

    label_font = QFont(font_family)
    label_font.setPixelSize(max(10, round(row_height * 0.35)))
    label_font.setBold(False)
    painter.setFont(label_font)
    label_metrics = QFontMetrics(label_font)
    line_height = label_metrics.height()

    for row in range(rows):
        cell_top = top + title_height + row * row_height
        if row > 0:
            painter.setPen(grid)
            painter.drawLine(QPointF(left, cell_top), QPointF(left + box_width, cell_top))
        for column in range(_SHEET_LEGEND_COLUMNS):
            cell_left = left + column * pair
            painter.setPen(grid)
            painter.drawLine(
                QPointF(cell_left + symbol_col, cell_top),
                QPointF(cell_left + symbol_col, cell_top + row_height),
            )
            if column > 0:
                painter.drawLine(QPointF(cell_left, cell_top), QPointF(cell_left, cell_top + row_height))
            index = row * _SHEET_LEGEND_COLUMNS + column
            if index >= len(active):
                continue
            cell = active[index]
            kind, color, label = cell.kind, cell.color, cell.label
            width = cell.width
            if labels and kind in labels and labels[kind].strip():
                label = labels[kind].strip()
            if cell.style_key and styles and cell.style_key in styles:
                color, width = styles[cell.style_key]
            symbol_rect = QRectF(
                cell_left + 4,
                cell_top + 4,
                max(8.0, symbol_col - 8),
                max(8.0, row_height - 8),
            )
            _paint_legend_symbol(painter, kind, color, symbol_rect, width, icons)
            lines = _wrap_text(label_metrics, label, label_col - 12)[:2]
            block = len(lines) * line_height
            text_top = cell_top + (row_height - block) / 2
            painter.setFont(label_font)
            painter.setPen(QColor("#1a1a1a"))
            for line_index, line in enumerate(lines):
                baseline = text_top + line_index * line_height + label_metrics.ascent()
                painter.drawText(QPointF(cell_left + symbol_col + 6, baseline), line)
    painter.restore()


def _sheet_legend_cells(options: ExportOptions) -> tuple[LegendCell, ...]:
    """成品图例只列当前画出的层。"""
    cells = legend_cells_or_default(decode_legend_cells(options.legend_cells))
    return legend_cells_for_sheet(
        cells,
        visible_line_keys=options.visible_line_keys,
        visible_place_keys=options.visible_place_keys,
        north_visible=legend_includes_north(cells),
    )


def _paint_sheet_legend(painter: QPainter, image: QImage, options: ExportOptions) -> None:
    """右下角施工图例。用户拖过的位置按比例套到当前图幅上。"""
    cells = _sheet_legend_cells(options)
    geom = _legend_geom(image.width(), cells)
    if options.legend_pos is not None:
        left = options.legend_pos[0] * image.width()
        top = options.legend_pos[1] * image.height()
    else:
        left = max(8.0, image.width() - geom.box_width - geom.margin)
        top = max(8.0, image.height() - geom.box_height - geom.margin)
    painter.save()
    painter.translate(left, top)
    paint_legend_block(
        painter,
        options.font_family,
        geom,
        _legend_style_pairs(options),
        _icon_map(options),
        _label_map(options),
        cells,
    )
    painter.restore()


def _legend_style_pairs(options: ExportOptions) -> dict[str, tuple[str, float]]:
    """图例线条格要显示的颜色和线宽。"""
    cells = legend_cells_or_default(decode_legend_cells(options.legend_cells))
    return resolved_line_styles(options.line_styles, cells)


def _label_map(options: ExportOptions) -> dict[str, str]:
    """符号名 → 自定义图例名称。空名字丢掉。"""
    return {kind: label for kind, label in options.legend_labels if kind and label.strip()}


def _paint_legend_symbol(
    painter: QPainter,
    kind: str,
    color: str,
    rect: QRectF,
    width: float = 1.0,
    icons: dict[str, str] | None = None,
) -> None:
    """画图例格子里的一个符号。有自定义图片时用图片，否则用内置几何。"""
    painter.save()
    if _paint_custom_icon(painter, kind, rect, icons or {}):
        painter.restore()
        return
    if kind == "north":
        # 格子小，圆要缩小，圆外的 N 才进得去，也不压住针尖。
        center, size = legend_north_arrow_layout(rect)
        draw_north_arrow(
            painter,
            center,
            size_px=size,
            map_rotation_rad=0.0,
            label_outside=True,
        )
    elif kind in {"office", "material", "team", "forklift", "house", "star"}:
        for path, fill, outlined in icon_geometry(marker_icon_name(kind), rect, QColor(color)):
            if outlined:
                painter.setPen(QPen(fill.darker(150), max(rect.width() * 0.045, 0.6)))
            else:
                painter.setPen(Qt.PenStyle.NoPen)
            painter.setBrush(fill)
            painter.drawPath(path)
    elif kind == "ring":
        painter.setPen(QPen(QColor(color), max(1.2, rect.width() * 0.08)))
        painter.setBrush(Qt.BrushStyle.NoBrush)
        margin = rect.width() * 0.22
        painter.drawEllipse(rect.adjusted(margin, margin, -margin, -margin))
    else:
        pen = QPen(QColor(color), max(0.8, min(width, rect.height() * 0.28)))
        pen.setCapStyle(Qt.PenCapStyle.RoundCap)
        painter.setPen(pen)
        painter.setBrush(Qt.BrushStyle.NoBrush)
        y = rect.center().y()
        painter.drawLine(QPointF(rect.left() + 2, y), QPointF(rect.right() - 2, y))
        if kind == "railway":
            tick = max(2.0, rect.height() * 0.22)
            for ratio in (0.28, 0.50, 0.72):
                x = rect.left() + rect.width() * ratio
                painter.drawLine(QPointF(x, y - tick), QPointF(x, y + tick))
    painter.restore()


def _nice_distance(meters: float) -> float:
    """把任意米数取整到 1/2/5×10ⁿ 这样的"好看"刻度。"""
    if meters <= 0:
        return 1.0
    exponent = math.floor(math.log10(meters))
    base = 10.0**exponent
    for multiplier in (1.0, 2.0, 5.0, 10.0):
        candidate = base * multiplier
        if candidate >= meters:
            return candidate
    return base * 10.0


def _paint_scale_bar(painter: QPainter, image: QImage, view: _View, options: ExportOptions, frame: SheetFrame) -> None:
    """
    比例尺贴在线路框的左下角。

    下边留白留给说明和图例，比例尺不再占那一块。
    墨卡托米是被纬度放大的，实际地面距离要乘 ``cos(纬度)``。
    不乘的话在高纬度会把比例尺读大，四十度的工地上能差三成。
    """
    _center_lon, center_lat = mercator_to_lonlat(view.center_x, view.center_y)
    latitude = float(center_lat[0])
    ground_meters_per_pixel = (1.0 / view.scale) * math.cos(math.radians(latitude))
    if not math.isfinite(ground_meters_per_pixel) or ground_meters_per_pixel <= 0:
        return

    target_pixels = image.width() * _SCALE_BAR_WIDTH_RATIO
    bar_meters = _nice_distance(target_pixels * ground_meters_per_pixel)
    bar_pixels = bar_meters / ground_meters_per_pixel
    if bar_pixels < 8:
        return

    font = QFont(options.font_family)
    font.setPixelSize(_LEGEND_FONT_PX)
    painter.save()
    painter.setFont(font)
    metrics = QFontMetrics(font)

    label = f"{bar_meters:.0f} m" if bar_meters < 1000 else f"{bar_meters / 1000:.0f} km"
    left = frame.left + 12
    bottom = frame.top + frame.content_height - 16
    text_width = metrics.horizontalAdvance(label)

    painter.setPen(QPen(QColor(255, 255, 255, 220), 4.0))
    painter.drawLine(QPointF(left, bottom), QPointF(left + bar_pixels, bottom))
    painter.drawLine(QPointF(left, bottom - 5), QPointF(left, bottom + 5))
    painter.drawLine(QPointF(left + bar_pixels, bottom - 5), QPointF(left + bar_pixels, bottom + 5))

    painter.setPen(QPen(QColor(40, 40, 40), 2.0))
    painter.drawLine(QPointF(left, bottom), QPointF(left + bar_pixels, bottom))
    painter.drawLine(QPointF(left, bottom - 5), QPointF(left, bottom + 5))
    painter.drawLine(QPointF(left + bar_pixels, bottom - 5), QPointF(left + bar_pixels, bottom + 5))

    text_origin = QPointF(left + bar_pixels / 2 - text_width / 2, bottom - 9)
    painter.setPen(QPen(QColor(255, 255, 255, 230)))
    painter.drawText(text_origin + QPointF(0, 1), label)
    painter.setPen(QPen(QColor(40, 40, 40)))
    painter.drawText(text_origin, label)
    painter.restore()


def _title_layout(
    text: str,
    font_family: str,
    sheet_width: int,
) -> tuple[QFont, QFontMetrics, list[str], list[float], int, int, float, float]:
    """图名字距和块大小。太宽时把字距收小，保证还落在纸内。"""
    scale = _type_scale(sheet_width)
    size = max(1, round(28 * scale))
    gap = round(8 * scale)
    font = QFont(font_family)
    font.setPixelSize(size)
    font.setBold(True)
    metrics = QFontMetrics(font)
    chars = list(text)
    widths = [metrics.horizontalAdvance(char) for char in chars]
    text_width = sum(widths) + gap * max(0, len(chars) - 1)
    available = max(8, sheet_width - 48)
    if text_width > available and len(chars) > 1:
        gap = max(0, int(gap - (text_width - available) / (len(chars) - 1)))
        text_width = sum(widths) + gap * (len(chars) - 1)
    return font, metrics, chars, widths, gap, size, text_width, float(size + 8)


def paint_title_block(painter: QPainter, text: str, font_family: str, sheet_width: int) -> QSizeF:
    """从当前原点画图名和下划线，返回这块字的宽高。"""
    stripped = text.strip()
    if not stripped:
        return QSizeF(0, 0)
    font, metrics, chars, widths, gap, size, text_width, block_h = _title_layout(stripped, font_family, sheet_width)
    painter.save()
    painter.setFont(font)
    painter.setPen(_TITLE_COLOR)
    cursor = 0.0
    baseline = float(metrics.ascent())
    for char, width in zip(chars, widths, strict=True):
        painter.drawText(QPointF(cursor, baseline), char)
        cursor += width + gap
    painter.setPen(QPen(_TITLE_COLOR, 1.6))
    painter.drawLine(QPointF(0, size + 4), QPointF(text_width, size + 4))
    painter.restore()
    return QSizeF(max(text_width, 1.0), block_h)


def default_title_origin(sheet_width: int, sheet_height: int, text: str, font_family: str) -> QPointF:
    """图名默认放在上边留白的正中。"""
    _font, _metrics, _chars, _widths, _gap, _size, text_width, block_h = _title_layout(
        text.strip() or "图",
        font_family,
        sheet_width,
    )
    frame = sheet_frame(sheet_width, sheet_height)
    top_gap = 16.0
    y = max(top_gap, (frame.top - block_h) / 2)
    if y + block_h > frame.top - 8.0:
        y = max(top_gap, frame.top - block_h - 8.0)
    return QPointF(
        max(8.0, (sheet_width - text_width) / 2),
        y,
    )


def _paint_header(painter: QPainter, image: QImage, options: ExportOptions, frame: SheetFrame) -> None:
    """图名放在上边留白正中：蓝色、字距拉开、下面一条横线。"""
    title = options.title.strip()
    subtitle = options.subtitle.strip()
    if not title and not subtitle:
        return
    painter.save()
    y = 4.0
    if title:
        if options.title_pos is not None:
            origin_x = options.title_pos[0] * image.width()
            y = options.title_pos[1] * image.height()
        else:
            origin = default_title_origin(image.width(), image.height(), title, options.font_family)
            origin_x = origin.x()
            y = origin.y()
        painter.save()
        painter.translate(origin_x, y)
        block = paint_title_block(painter, title, options.font_family, image.width())
        painter.restore()
        y = y + block.height() + 4

    if subtitle:
        scale = _type_scale(image.width())
        font = QFont(options.font_family)
        font.setPixelSize(max(12, round(13 * scale)))
        font.setBold(False)
        painter.setFont(font)
        metrics = QFontMetrics(font)
        width = metrics.horizontalAdvance(subtitle)
        x = max(frame.left, (image.width() - width) / 2)
        painter.setPen(QColor(70, 70, 70))
        painter.drawText(QPointF(x, y + metrics.ascent()), subtitle)
    painter.restore()


def _note_pixel_size(requested: int, fallback: int, sheet_width: int) -> int:
    """说明字号。用户填的是 960 宽预览上的像素，更大的成品按图宽放大。"""
    base = requested if requested > 0 else fallback
    return max(8, round(base * max(sheet_width, 1) / 960.0))


#: 说明与图边、说明与图例之间留出的间隙。用户反馈 12 像素贴边太近。
NOTE_SIDE_GAP = 28.0


def _legend_left(sheet_width: int, cells: tuple[LegendCell, ...] | list[LegendCell] | None = None) -> float:
    """默认图例左缘。说明排版要给它留出间隙。"""
    geom = _legend_geom(sheet_width, cells)
    return max(8.0, float(sheet_width) - geom.box_width - geom.margin)


def fit_note_beside_legend(
    *,
    note_x: float,
    note_width: float,
    legend_left: float,
    sheet_width: int,
    gap: float = NOTE_SIDE_GAP,
) -> tuple[float, float]:
    """
    把说明收进图例左侧，左右都留出小间隙。

    用户把说明拖到图例上，或把说明拉得太宽时，先尽量左移保住宽度；
    左边也顶到边距后，再收窄说明。
    """
    left_limit = max(gap, 0.0)
    right_limit = min(float(sheet_width) - gap, legend_left - gap)
    if right_limit < left_limit + 48.0:
        right_limit = left_limit + 48.0
    width = max(48.0, min(float(note_width), right_limit - left_limit))
    x = float(note_x)
    if x < left_limit:
        x = left_limit
    if x + width > right_limit:
        x = right_limit - width
    if x < left_limit:
        x = left_limit
        width = max(48.0, right_limit - x)
    return x, width


def fit_note_inside_sheet(
    *,
    note_x: float,
    note_y: float,
    note_width: float,
    note_height: float,
    legend_left: float,
    sheet_width: int,
    sheet_height: int,
    gap: float = NOTE_SIDE_GAP,
    snap_bottom: bool = False,
) -> tuple[float, float, float]:
    """
    把说明收进图框内侧。

    左右仍按图例留缝。底边超出图框时上移；``snap_bottom`` 为真时，
    靠近下边框就吸到同一条缝上。
    """
    x, width = fit_note_beside_legend(
        note_x=note_x,
        note_width=note_width,
        legend_left=legend_left,
        sheet_width=sheet_width,
        gap=gap,
    )
    bottom_limit = float(sheet_height) - gap
    y = float(note_y)
    if y + note_height > bottom_limit:
        y = bottom_limit - note_height
    if snap_bottom and abs((y + note_height) - bottom_limit) <= gap:
        y = bottom_limit - note_height
    if y < gap:
        y = gap
    return x, y, width


def _note_layout(
    heading: str,
    body: str,
    font_family: str,
    sheet_width: int,
    *,
    heading_px: int = 0,
    body_px: int = 0,
    sheet_height: int = 0,
    box_width: float = 0.0,
) -> tuple[QFont, QFont, list[str], float, float, float]:
    """说明块的字体、折行和宽高。宽高用来做图层的可点范围。"""
    scale = _type_scale(sheet_width)
    max_width = box_width if box_width > 0 else min(sheet_width * 0.46, 620 * scale)
    beside_legend = _legend_left(sheet_width) - NOTE_SIDE_GAP - NOTE_SIDE_GAP
    max_width = max(48.0, min(max_width, float(max(sheet_width - 16, 48)), beside_legend))
    heading_font = QFont(font_family)
    heading_height = 0.0
    heading_width = 0.0
    if heading:
        heading_size = (
            _note_pixel_size(heading_px, 18, sheet_width)
            if heading_px
            else max(1, round(18 * scale))
        )
        heading_font.setPixelSize(heading_size)
        heading_font.setBold(True)
        heading_height = heading_font.pixelSize() + 8
        heading_width = QFontMetrics(heading_font).horizontalAdvance(heading)
    body_font = QFont(font_family)
    body_size = (
        _note_pixel_size(body_px, 13, sheet_width) if body_px else max(1, round(13 * scale))
    )
    body_font.setPixelSize(body_size)
    body_font.setBold(False)
    body_metrics = QFontMetrics(body_font)
    line_height = note_line_height(body_metrics)
    lines = _wrap_text(body_metrics, body, max_width) if body else []
    if sheet_height > 0:
        max_height = max(sheet_height * 0.36, heading_height + line_height)
        kept: list[str] = []
        used = heading_height
        for line in lines:
            if used + line_height > max_height and kept:
                kept[-1] = kept[-1].rstrip("…") + "…"
                break
            kept.append(line)
            used += line_height
        lines = kept
    line_width = max((body_metrics.horizontalAdvance(line) for line in lines), default=0.0)
    used_width = max(heading_width, line_width, 8.0)
    if box_width > 0:
        used_width = max(used_width, min(box_width, float(max(sheet_width - 16, 48))))
    box_height = heading_height + len(lines) * line_height
    return heading_font, body_font, lines, heading_height, used_width, box_height


#: 说明正文行距系数。字体默认行高偏松，压到 1.12 倍更接近施工图的紧凑排版。
_NOTE_LINE_SPACING = 1.12


def note_line_height(metrics: QFontMetrics) -> float:
    """说明正文的行高。段前段后压紧，避免行与行之间空出太多。"""
    return max(float(metrics.ascent() + metrics.descent()), metrics.height() / _NOTE_LINE_SPACING)


def paint_note_block(
    painter: QPainter,
    heading: str,
    body: str,
    font_family: str,
    sheet_width: int,
    *,
    heading_px: int = 0,
    body_px: int = 0,
    sheet_height: int = 0,
    box_width: float = 0.0,
) -> QSizeF:
    """从当前原点画橙色小标题和黑色正文。"""
    heading = heading.strip()
    body = body.strip()
    if not heading and not body:
        return QSizeF(0, 0)
    heading_font, body_font, lines, heading_height, box_width, box_height = _note_layout(
        heading,
        body,
        font_family,
        sheet_width,
        heading_px=heading_px,
        body_px=body_px,
        sheet_height=sheet_height,
        box_width=box_width,
    )
    painter.save()
    if heading:
        painter.setFont(heading_font)
        painter.setPen(_NOTE_HEADING_COLOR)
        painter.drawText(QPointF(0, QFontMetrics(heading_font).ascent()), heading)
    painter.setFont(body_font)
    painter.setPen(_NOTE_BODY_COLOR)
    body_metrics = QFontMetrics(body_font)
    line_height = note_line_height(body_metrics)
    for index, line in enumerate(lines):
        baseline = heading_height + index * line_height + body_metrics.ascent()
        painter.drawText(QPointF(0, baseline), line)
    painter.restore()
    return QSizeF(box_width, max(box_height, 1.0))


def default_note_origin(
    sheet_width: int,
    sheet_height: int,
    heading: str,
    body: str,
    font_family: str,
    *,
    heading_px: int = 0,
    body_px: int = 0,
) -> QPointF:
    """说明默认贴在左下角，不压到线路框里。"""
    _heading_font, _body_font, _lines, _heading_height, _box_width, box_height = _note_layout(
        heading.strip(),
        body.strip(),
        font_family,
        sheet_width,
        heading_px=heading_px,
        body_px=body_px,
        sheet_height=sheet_height,
    )
    padding = NOTE_SIDE_GAP
    origin_y = sheet_height - padding - box_height
    if origin_y < padding:
        origin_y = padding
    fitted_x, _fitted_width = fit_note_beside_legend(
        note_x=padding,
        note_width=_box_width,
        legend_left=_legend_left(sheet_width),
        sheet_width=sheet_width,
    )
    return QPointF(fitted_x, origin_y)


def _paint_note(painter: QPainter, image: QImage, options: ExportOptions, _frame: SheetFrame) -> None:
    """左下角说明：橙色小标题，下面是黑色正文。"""
    heading = options.note_heading.strip()
    body = options.note_body.strip()
    if not heading and not body:
        return
    if options.note_pos is not None:
        origin = QPointF(options.note_pos[0] * image.width(), options.note_pos[1] * image.height())
    else:
        origin = default_note_origin(
            image.width(),
            image.height(),
            heading,
            body,
            options.font_family,
            heading_px=options.note_heading_px,
            body_px=options.note_body_px,
        )
    box_width = options.note_width * image.width() if options.note_width > 0 else 0.0
    _heading_font, _body_font, _lines, _heading_height, used_width, _box_height = _note_layout(
        heading,
        body,
        options.font_family,
        image.width(),
        heading_px=options.note_heading_px,
        body_px=options.note_body_px,
        sheet_height=image.height(),
        box_width=box_width,
    )
    legend_left = float(image.width())
    if options.show_legend:
        cells = _sheet_legend_cells(options)
        geom = _legend_geom(image.width(), cells)
        if options.legend_pos is not None:
            legend_left = options.legend_pos[0] * image.width()
        else:
            legend_left = max(8.0, image.width() - geom.box_width - geom.margin)
    fitted_x, fitted_y, fitted_width = fit_note_inside_sheet(
        note_x=origin.x(),
        note_y=origin.y(),
        note_width=used_width,
        note_height=_box_height,
        legend_left=legend_left,
        sheet_width=image.width(),
        sheet_height=image.height(),
        snap_bottom=options.note_pos is None,
    )
    painter.save()
    painter.translate(QPointF(fitted_x, fitted_y))
    paint_note_block(
        painter,
        heading,
        body,
        options.font_family,
        image.width(),
        heading_px=options.note_heading_px,
        body_px=options.note_body_px,
        sheet_height=image.height(),
        box_width=fitted_width,
    )
    painter.restore()


def _paint_sheet_border(painter: QPainter, width: int, height: int) -> None:
    """整张图的双线边框：外粗内细，和施工图图框一致。"""
    if width < 40 or height < 40:
        return
    painter.save()
    painter.setBrush(Qt.BrushStyle.NoBrush)
    painter.setPen(QPen(QColor("#2a6faf"), 3.0))
    painter.drawRect(QRectF(10, 10, width - 20, height - 20))
    painter.setPen(QPen(QColor("#2a6faf"), 1.0))
    painter.drawRect(QRectF(15, 15, width - 30, height - 30))
    painter.restore()


def _draw_halo_text_at(painter: QPainter, origin: QPointF, text: str, color: QColor) -> None:
    """在给定基线位置写带白边的文字。"""
    painter.setPen(QColor(255, 255, 255, 235))
    for dx, dy in ((-1, 0), (1, 0), (0, -1), (0, 1), (-1, -1), (1, 1), (-1, 1), (1, -1)):
        painter.drawText(origin + QPointF(dx, dy), text)
    painter.setPen(color)
    painter.drawText(origin, text)

