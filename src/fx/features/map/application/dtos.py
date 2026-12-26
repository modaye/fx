"""地图 Application 稳定 DTO。

导出参数和结果放在这里，避免 Application API 为了类型注解去加载 Qt 渲染器。
底图源、符号库和图片对象对 Application 保持不透明，由 Drawing / Presentation 解释。
"""

from __future__ import annotations

from dataclasses import dataclass
from enum import Enum
from typing import Any

from fx.features.map.domain.annotations import AnnotationDocument
from fx.features.map.domain.context import ContextCategory, category_spec
from fx.features.map.domain.document import SourceCrs
from fx.features.map.domain.sheet_edit import PlacedText, SheetFacts

_DEFAULT_PADDING_RATIO = 0.05
"""要素外接框四周留白的默认比例。与渲染器历史默认值一致。"""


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

    basemap: Any | None = None
    """底图数据源。``None`` 表示不铺底图，只在底色上画要素。"""

    overlay: Any | None = None
    """叠加的参考瓦片层（如中文注记）。``None`` 表示不叠。"""

    max_zoom: int = 16
    """底图最高级别上限。级别越高越清晰，下载量也越大。"""

    padding_ratio: float = _DEFAULT_PADDING_RATIO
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

    symbols: Any | None = None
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

    sheet_inset: float = 28.0
    """说明框和图例离图边的内边距，单位是当前图像素。两个框共用这一项。"""

    road_source: str = "osm"
    """高速、国道、省道的数据来源。``osm`` 用 OpenStreetMap，``tianditu`` 用天地图公路。"""


@dataclass(frozen=True, slots=True)
class ExportResult:
    """导出结果：图片本身，以及一份可以写进状态栏的统计。"""

    image: Any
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


__all__ = ["ExportOptions", "ExportResult", "ImageFormat"]
