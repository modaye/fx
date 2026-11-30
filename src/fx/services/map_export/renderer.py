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
from dataclasses import dataclass
from enum import Enum

from loguru import logger
from PySide6.QtCore import QPointF, QRectF, Qt
from PySide6.QtGui import (
    QColor,
    QFont,
    QFontMetrics,
    QImage,
    QPainter,
    QPen,
    QPolygonF,
    QTransform,
)

from fx.services.map_annotations.model import AnnotationDocument
from fx.services.map_annotations.symbols import SymbolLibrary, default_symbol_library
from fx.services.map_context.model import (
    ContextBundle,
    ContextCategory,
    ContextFeature,
    category_spec,
)
from fx.services.map_export.tile_fetcher import (
    TileFetcher,
    covering_tile_keys,
    tile_pixel_rect,
)
from fx.services.ovital.model import (
    GeometryKind,
    MapDocument,
    MapFeature,
    MapPart,
    SourceCrs,
)
from fx.services.ovital.projection import (
    TILE_PIXELS,
    WebMercatorProjector,
    mercator_to_lonlat,
    zoom_for_scale,
)
from fx.ui.widgets.annotation_painter import (
    draw_legend_table,
    paint_pins,
    paint_text_boxes,
)
from fx.ui.widgets.map_theme import (
    DEFAULT_LINE_WIDTH,
    HALO_COLOR,
    LABEL_COLOR,
    MAP_BACKGROUND,
    MAX_LINE_WIDTH,
    MIN_LINE_WIDTH,
    folder_color,
)
from fx.ui.widgets.tile_sources import TileGrid, TileSource

__all__ = [
    "ExportOptions",
    "ExportResult",
    "ImageFormat",
    "render_map_image",
]

_MARGIN_PX = 40
"""图幅四周用于容纳标题、图例、比例尺的安全边距。"""

_LEGEND_MARGIN_PX = 18
"""图例距图片边缘的距离。"""

_LEGEND_PADDING_PX = 12
_LEGEND_ROW_HEIGHT_PX = 22
_LEGEND_SWATCH_PX = 18
_LEGEND_TITLE_PX = 15
_LEGEND_FONT_PX = 13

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

    draw_project_features: bool = True
    """是否绘制项目自己的要素（``.ovkml`` / ``.ovobj`` 内容）。"""

    draw_feature_labels: bool = True
    """是否绘制项目要素名称。"""

    show_legend: bool = True
    """是否绘制图例。"""

    show_scale_bar: bool = True
    """是否绘制比例尺。"""

    title: str = ""
    """图片标题，写在左上角。空串表示不写。"""

    subtitle: str = ""
    """标题下的副标题，通常写坐标系与数据来源。"""

    font_family: str = "Microsoft YaHei"
    """标注与图例使用的字体。"""

    jpeg_quality: int = 92
    """JPEG 质量，1~100。PNG 忽略此项。"""

    allow_network: bool = True
    """是否允许联网取瓦片。``False`` 时只用磁盘已有的。"""

    annotations: AnnotationDocument | None = None
    """用户在图上添加的符号与文本框。``None`` 表示不画标注层。"""

    symbols: SymbolLibrary | None = None
    """符号库，用于把标注里的 ``symbol_key`` 解析成图标。``None`` 时用进程默认库。"""

    viewport: tuple[float, float, float, float] | None = None
    """手动指定的导出范围，Web 墨卡托米 ``(west, south, east, north)``。

    ``None`` 时按数据自动求范围。用户在画布上框选一块区域导出时传这个，
    才能做到"我框哪儿就出哪儿"。框选用世界坐标而不是屏幕像素：
    两者换算依赖当时的窗口尺寸，存屏幕像素换个窗口就错位。
    """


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


class _View:
    """
    世界坐标（WGS84 墨卡托米）→ 导出图像素。

    单独抽出来而不用 ``MapCamera``，是因为导出不需要旋转、不需要交互式的
    ``recenter_on``，只需要一次性的中心 + 比例。但换算公式与
    :meth:`MapCamera.world_to_screen` 一致（y 轴翻转），否则图会上下颠倒。
    """

    __slots__ = ("center_x", "center_y", "height", "scale", "width")

    def __init__(self, center_x: float, center_y: float, scale: float, width: int, height: int) -> None:
        self.center_x = center_x
        self.center_y = center_y
        self.scale = scale
        self.width = width
        self.height = height

    def to_pixel(self, x: float, y: float) -> QPointF:
        """世界坐标 → 图像像素。屏幕 y 向下，所以世界 y 取反。"""
        return QPointF(
            self.width / 2 + (x - self.center_x) * self.scale,
            self.height / 2 - (y - self.center_y) * self.scale,
        )

    def transform(self) -> QTransform:
        """世界坐标 → 图像像素的 ``QTransform``，供贴瓦片时用。"""
        mapped = QTransform()
        mapped.translate(self.width / 2, self.height / 2)
        mapped.scale(self.scale, -self.scale)
        mapped.translate(-self.center_x, -self.center_y)
        return mapped

    def visible_bounds(self) -> tuple[float, float, float, float]:
        """视口四角在墨卡托平面上的外接矩形。"""
        half_w = self.width / 2 / self.scale
        half_h = self.height / 2 / self.scale
        return (
            self.center_x - half_w,
            self.center_y - half_h,
            self.center_x + half_w,
            self.center_y + half_h,
        )


def render_map_image(
    document: MapDocument | None,
    context: ContextBundle | None,
    options: ExportOptions,
) -> ExportResult:
    """
    渲染一张导出图。

    参数:
        document: 项目要素。``None`` 表示只画上下文（纯周边环境图）。
        context: 周边要素。``None`` 或空 bundle 表示不画上下文层。
        options: 导出参数。

    返回:
        :class:`ExportResult`，含图片与统计。

    异常:
        ValueError: 没有任何可画内容，或导出尺寸非法。
    """
    if options.width < 64 or options.height < 64:
        raise ValueError(f"导出尺寸过小: {options.width}×{options.height}")

    warnings: list[str] = []
    projector = WebMercatorProjector(_effective_crs(document))

    # 先无条件投影一遍：导出范围由**数据**决定，与"要不要画这一层"无关。
    # 否则勾掉"绘制项目要素"就会连视野一起改变，导出图内容会莫名地跳。
    feature_shapes = _project_features(document, projector)
    context_layers = _project_context(context, projector)

    bounds = _merge_bounds(
        [shape.bounds for shape in feature_shapes]
        + [shape.bounds for layer in context_layers for shape in layer.shapes]
    )
    if bounds is None:
        raise ValueError("没有可绘制的要素：请确认地图文件里有内容，或打开了周边要素层。")

    if not options.draw_project_features:
        feature_shapes = []

    view = _build_view(bounds, options)
    image = QImage(options.width, options.height, QImage.Format.Format_RGB32)
    image.fill(MAP_BACKGROUND)

    painter = QPainter(image)
    tile_count = 0
    basemap_missing = False
    zoom = 0
    try:
        painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        painter.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform, True)
        painter.setRenderHint(QPainter.RenderHint.TextAntialiasing, True)

        tile_count, zoom, basemap_missing = _paint_basemap(painter, view, options, warnings)
        _paint_context(painter, view, context_layers, options)
        _paint_features(painter, view, feature_shapes, options)
        # 标注必须在要素之上：图标和文本框不能被线条压住。
        annotation_boxes = _paint_annotations(painter, view, image, options)
        if options.show_legend and options.annotations is None:
            # 只在没有自定义标注时画自动图例。有标注时图例由标注层自己画，
            # 两套图例同时出现会让用户不知道哪个算数。
            _paint_legend(painter, image, feature_shapes, context_layers, context, options)
        if options.show_legend and options.annotations is not None and options.annotations.legend_visible:
            _paint_annotation_legend(painter, image, options, annotation_boxes)
        if options.show_scale_bar:
            _paint_scale_bar(painter, image, view, options)
        _paint_header(painter, image, options)
        _paint_attribution(painter, image, context, options)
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

    category: ContextCategory | None = None
    """上下文要素的类别。项目要素为 ``None``。"""


@dataclass(slots=True)
class _ContextLayer:
    """上下文的一类要素，已按类别配好样式。"""

    category: ContextCategory
    shapes: list[_Shape]


def _effective_crs(document: MapDocument | None) -> SourceCrs:
    """文档声明的坐标系。没有文档时按 WGS84。"""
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
    anchor = points[0] if points else QPointF((bounds[0] + bounds[2]) / 2, (bounds[1] + bounds[3]) / 2)
    return _Shape(
        parts=polys,
        points=points,
        color=color,
        width=width,
        label=feature.name,
        label_anchor=anchor,
        bounds=bounds,
        folder=feature.folder,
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


def _build_view(bounds: tuple[float, float, float, float], options: ExportOptions) -> _View:
    """
    按要素范围与图幅比例算出绘制窗口。

    给了 ``options.viewport`` 时以它为准——用户在画布上框选的区域就是导出范围。
    单点要素的包围盒宽高为 0，直接按 1e-6 除会得到天文数字的比例，
    所有坐标溢出。退化时给一个约 1 公里的窗口，效果是"以该点为中心的街区图"。
    """
    min_x, min_y, max_x, max_y = options.viewport if options.viewport is not None else bounds
    span_x = max(max_x - min_x, 1.0)
    span_y = max(max_y - min_y, 1.0)
    _DEGENERATE_SPAN = 1_000.0
    span_x = max(span_x, _DEGENERATE_SPAN)
    span_y = max(span_y, _DEGENERATE_SPAN)

    usable_w = max(options.width - _MARGIN_PX * 2, 1)
    usable_h = max(options.height - _MARGIN_PX * 2, 1)
    padding = max(0.0, min(options.padding_ratio, 0.4))
    scale = min(usable_w * (1 - padding) / span_x, usable_h * (1 - padding) / span_y)
    scale = max(scale, 1e-9)
    return _View(
        center_x=(min_x + max_x) / 2,
        center_y=(min_y + max_y) / 2,
        scale=scale,
        width=options.width,
        height=options.height,
    )


# --------------------------------------------------------------- 绘制


def _paint_basemap(
    painter: QPainter,
    view: _View,
    options: ExportOptions,
    warnings: list[str],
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
            keys = covering_tile_keys(bounds, zoom, limit=_MAX_TILE_COUNT)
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
    painter.resetTransform()

    fetcher = TileFetcher(source, allow_network=options.allow_network)
    tiles = fetcher.load(keys)
    for key, image in tiles.items():
        _paint_tile(painter, view, source, key, image)

    if options.overlay is not None:
        overlay_fetcher = TileFetcher(options.overlay, allow_network=options.allow_network)
        overlay_keys = [(zoom, tx, ty) for zoom, tx, ty in keys if zoom <= options.overlay.max_zoom]
        overlay_tiles = overlay_fetcher.load(overlay_keys)
        painter.save()
        painter.setOpacity(options.overlay.opacity)
        for key, image in overlay_tiles.items():
            _paint_tile(painter, view, options.overlay, key, image)
        painter.restore()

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
    if not source.grid.needs_correction:
        left, top, width, height = tile_pixel_rect(tx, ty, zoom, bounds, (view.width, view.height))
        # 直接让 painter 把 256×256 的瓦片缩放铺到目标矩形。自己先 scaled() 一遍
        # 等于做两次插值（先失真一次再缩放一次），还多占一份整图大小的内存。
        painter.drawImage(QRectF(left, top, width, height), image)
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
    from fx.ui.widgets.ovital_tile_layer import tile_world_quad

    return tile_world_quad(tx, ty, zoom, grid)


def _paint_context(
    painter: QPainter,
    view: _View,
    layers: list[_ContextLayer],
    options: ExportOptions,
) -> None:
    """画周边环境。先线面后名称，避免文字被后画的线压住。"""
    painter.save()
    for layer in layers:
        spec = category_spec(layer.category)
        if spec.width > 0:
            pen = QPen(QColor(spec.color), max(spec.width, 0.6))
            pen.setCosmetic(False)
            if spec.dashed:
                pen.setStyle(Qt.PenStyle.DashLine)
                pen.setDashPattern([4.0, 3.0])
            painter.setPen(pen)
            painter.setBrush(Qt.BrushStyle.NoBrush)
            for shape in layer.shapes:
                for polygon, _closed in shape.parts:
                    painter.drawPolyline(_to_pixels(polygon, view))
    painter.restore()

    painter.save()
    font = QFont(options.font_family)
    for layer in layers:
        spec = category_spec(layer.category)
        if spec.label_font_px <= 0:
            continue
        font.setPixelSize(spec.label_font_px)
        painter.setFont(font)
        for shape in layer.shapes:
            if not shape.label or shape.label_anchor is None:
                continue
            _draw_text_with_halo(painter, view.to_pixel(shape.label_anchor.x(), shape.label_anchor.y()), shape.label, QColor(spec.color))
    painter.restore()


def _paint_features(
    painter: QPainter,
    view: _View,
    shapes: list[_Shape],
    options: ExportOptions,
) -> None:
    """画项目要素。线宽和颜色与预览画布一致。"""
    painter.save()
    painter.setBrush(Qt.BrushStyle.NoBrush)
    for shape in shapes:
        pen = QPen(shape.color, max(shape.width, 0.8))
        pen.setCapStyle(Qt.PenCapStyle.RoundCap)
        pen.setJoinStyle(Qt.PenJoinStyle.RoundJoin)
        painter.setPen(pen)
        for polygon, _closed in shape.parts:
            painter.drawPolyline(_to_pixels(polygon, view))
    painter.restore()

    painter.save()
    painter.setPen(Qt.PenStyle.NoPen)
    painter.setBrush(Qt.BrushStyle.NoBrush)
    for shape in shapes:
        if not shape.points:
            continue
        painter.setBrush(shape.color)
        for point in shape.points:
            screen = view.to_pixel(point.x(), point.y())
            painter.drawEllipse(screen, 4.0, 4.0)
    painter.restore()

    if not options.draw_feature_labels:
        return
    painter.save()
    font = QFont(options.font_family)
    font.setPixelSize(14)
    font.setBold(True)
    painter.setFont(font)
    for shape in shapes:
        if not shape.label or shape.label_anchor is None:
            continue
        _draw_text_with_halo(painter, view.to_pixel(shape.label_anchor.x(), shape.label_anchor.y()), shape.label, LABEL_COLOR)
    painter.restore()


def _to_pixels(polygon: QPolygonF, view: _View) -> QPolygonF:
    """世界坐标折线 → 图像像素折线。"""
    return QPolygonF([view.to_pixel(point.x(), point.y()) for point in polygon])


def _draw_text_with_halo(painter: QPainter, anchor: QPointF, text: str, color: QColor) -> None:
    """白边再写彩色字。压在深色影像或密线路上也能读清。"""
    origin = QPointF(anchor.x() + 7, anchor.y() - 5)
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


def _paint_annotations(
    painter: QPainter,
    view: _View,
    image: QImage,
    options: ExportOptions,
) -> list[QRectF]:
    """
    画用户标注：图钉 + 文本框。

    图钉走世界坐标映射（跟着地图走），文本框走图幅锚定（贴在图边）。
    这是两类锚定的分界点，也是本模块唯一需要同时处理两种坐标的地方。

    返回文本框占用的矩形，供图例避让。
    """
    annotations = options.annotations
    if annotations is None:
        return []
    library = options.symbols if options.symbols is not None else default_symbol_library()

    # 导出图通常比预览窗口大。按短边比例放大图标与文字，否则 1600 宽的图上
    # 32 像素的小房子会小得像颗芝麻。
    scale_hint = _annotation_scale_hint(options)

    paint_pins(
        painter,
        annotations.pins,
        library.fallback,
        lambda lon, lat: _world_point(view, lon, lat),
        scale_hint=scale_hint,
    )
    frame = QRectF(0, 0, image.width(), image.height())
    return paint_text_boxes(painter, annotations.texts, frame, scale_hint=scale_hint)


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


def _paint_annotation_legend(
    painter: QPainter,
    image: QImage,
    options: ExportOptions,
    text_boxes: list[QRectF],
) -> None:
    """画用户标注的图例表格，只列画布上实际存在的符号。"""
    annotations = options.annotations
    if annotations is None:
        return
    library = options.symbols if options.symbols is not None else default_symbol_library()
    frame = QRectF(0, 0, image.width(), image.height())
    draw_legend_table(
        painter,
        annotations,
        library.fallback,
        frame,
        scale_hint=_annotation_scale_hint(options),
        avoid=text_boxes,
    )


# --------------------------------------------------------------- 图框装饰


def _paint_legend(
    painter: QPainter,
    image: QImage,
    features: list[_Shape],
    layers: list[_ContextLayer],
    context: ContextBundle | None,
    options: ExportOptions,
) -> None:
    """
    右下角图例。

    只列**实际出现在图上的**东西：没画项目要素就不出现"项目要素"一节，
    没有河流就不出现"河流"一行。图例比图本身多一行是常见事故。
    """
    rows: list[tuple[QColor, str, bool]] = []
    if features:
        folders: list[str] = []
        for shape in features:
            if shape.folder and shape.folder not in folders:
                folders.append(shape.folder)
        if folders:
            for folder in folders:
                rows.append((_folder_swatch(features, folder), folder, False))
        else:
            rows.append((features[0].color, "项目要素", False))
    for layer in layers:
        spec = category_spec(layer.category)
        rows.append((QColor(spec.color), spec.legend, spec.dashed))

    if not rows:
        return

    font = QFont(options.font_family)
    font.setPixelSize(_LEGEND_FONT_PX)
    title_font = QFont(options.font_family)
    title_font.setPixelSize(_LEGEND_TITLE_PX)
    title_font.setBold(True)
    metrics = QFontMetrics(font)
    title_metrics = QFontMetrics(title_font)

    text_width = max([metrics.horizontalAdvance(label) for _color, label, _dashed in rows] + [0])
    title_width = title_metrics.horizontalAdvance("图例")
    content_width = max(text_width + _LEGEND_SWATCH_PX + 10, title_width)
    box_width = content_width + _LEGEND_PADDING_PX * 2
    box_height = _LEGEND_PADDING_PX * 2 + title_metrics.height() + _LEGEND_ROW_HEIGHT_PX * len(rows)

    left = image.width() - box_width - _LEGEND_MARGIN_PX
    top = image.height() - box_height - _LEGEND_MARGIN_PX

    painter.save()
    painter.setPen(QPen(QColor(0, 0, 0, 60), 1.0))
    painter.setBrush(QColor(255, 255, 255, 235))
    painter.drawRoundedRect(QRectF(left, top, box_width, box_height), 6.0, 6.0)

    painter.setFont(title_font)
    painter.setPen(LABEL_COLOR)
    painter.drawText(QPointF(left + _LEGEND_PADDING_PX, top + _LEGEND_PADDING_PX + title_metrics.ascent()), "图例")

    painter.setFont(font)
    row_top = top + _LEGEND_PADDING_PX + title_metrics.height()
    for index, (color, label, dashed) in enumerate(rows):
        center_y = row_top + index * _LEGEND_ROW_HEIGHT_PX + _LEGEND_ROW_HEIGHT_PX / 2
        swatch_left = left + _LEGEND_PADDING_PX
        if dashed:
            pen = QPen(color, 2.0, Qt.PenStyle.DashLine)
            painter.setPen(pen)
            painter.drawLine(
                QPointF(swatch_left, center_y),
                QPointF(swatch_left + _LEGEND_SWATCH_PX, center_y),
            )
        else:
            painter.setPen(QPen(color, 3.0))
            painter.drawLine(
                QPointF(swatch_left, center_y),
                QPointF(swatch_left + _LEGEND_SWATCH_PX, center_y),
            )
        painter.setPen(LABEL_COLOR)
        painter.drawText(
            QPointF(swatch_left + _LEGEND_SWATCH_PX + 8, center_y + metrics.ascent() / 2 - 1),
            label,
        )
    painter.restore()


def _folder_swatch(features: list[_Shape], folder: str) -> QColor:
    """某个文件夹在图例里的颜色。取该文件夹第一个要素的颜色。"""
    for shape in features:
        if shape.folder == folder:
            return shape.color
    return features[0].color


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


def _paint_scale_bar(painter: QPainter, image: QImage, view: _View, options: ExportOptions) -> None:
    """
    左下角比例尺。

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
    left = _LEGEND_MARGIN_PX + 6
    bottom = image.height() - _LEGEND_MARGIN_PX - 6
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


def _paint_header(painter: QPainter, image: QImage, options: ExportOptions) -> None:
    """左上角标题与副标题。都没有内容时什么都不画。"""
    if not options.title and not options.subtitle:
        return
    painter.save()
    font = QFont(options.font_family)
    x = _LEGEND_MARGIN_PX + 6
    y = _LEGEND_MARGIN_PX + 6

    if options.title:
        font.setPixelSize(20)
        font.setBold(True)
        painter.setFont(font)
        metrics = QFontMetrics(font)
        y += metrics.ascent()
        _draw_halo_text_at(painter, QPointF(x, y), options.title, QColor(20, 20, 20))
        y += metrics.descent() + 4

    if options.subtitle:
        font.setPixelSize(13)
        font.setBold(False)
        painter.setFont(font)
        metrics = QFontMetrics(font)
        y += metrics.ascent()
        _draw_halo_text_at(painter, QPointF(x, y), options.subtitle, QColor(70, 70, 70))
    painter.restore()


def _paint_attribution(
    painter: QPainter,
    image: QImage,
    context: ContextBundle | None,
    options: ExportOptions,
) -> None:
    """右上角数据来源。授权要求署名时这一行必须出现。"""
    notes: list[str] = []
    if context is not None and context.attribution:
        notes.append(context.attribution)
    if options.basemap is not None and options.basemap.attribution:
        notes.append(options.basemap.attribution)
    if not notes:
        return
    text = " ｜ ".join(dict.fromkeys(notes))
    font = QFont(options.font_family)
    font.setPixelSize(12)
    painter.save()
    painter.setFont(font)
    metrics = QFontMetrics(font)
    width = metrics.horizontalAdvance(text)
    x = image.width() - width - _LEGEND_MARGIN_PX
    y = _LEGEND_MARGIN_PX + metrics.ascent()
    _draw_halo_text_at(painter, QPointF(x, y), text, QColor(60, 60, 60))
    painter.restore()


def _draw_halo_text_at(painter: QPainter, origin: QPointF, text: str, color: QColor) -> None:
    """在给定基线位置写带白边的文字。"""
    painter.setPen(QColor(255, 255, 255, 235))
    for dx, dy in ((-1, 0), (1, 0), (0, -1), (0, 1), (-1, -1), (1, 1), (-1, 1), (1, -1)):
        painter.drawText(origin + QPointF(dx, dy), text)
    painter.setPen(color)
    painter.drawText(origin, text)

