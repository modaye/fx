"""地图标注数据模型：符号、图钉、文本框、标注文档。

## 两类锚定，别混在一起

参考图里有两类东西，锚定方式本质不同：

* **图钉**（项目部、材料站、施工班组）钉在**经纬度**上。缩放平移时要跟着地图走，
  否则一改视野就全跑偏。
* **文本框**（工程简要说明）与**图例表格**钉在**图幅**上。它们是排版元素，
  换一个导出尺寸也应该待在左下角、右下角。

两者混成一个"标注"类型是常见的错，最后会写出大量 ``if 是文本框 then 否则`` 的分支。
这里分成 :class:`PinAnnotation` 与 :class:`TextBoxAnnotation`，各管各的。

## 尺寸单位

图钉的图标尺寸用**屏幕像素**，不随缩放变化。否则放大到 z16，一个 32 像素的
小房子会变成满屏色块。文本框的字号同理。

## 为什么不依赖 Qt

模型要能在后台线程里构造、能单独跑单测、能存成 JSON。
``QColor`` / ``QPointF`` 这些都不放进来。
"""

from __future__ import annotations

import uuid
from dataclasses import dataclass, field, replace
from enum import Enum

__all__ = [
    "AnchorCorner",
    "AnnotationDocument",
    "LineAnnotation",
    "NorthArrowSpec",
    "PinAnnotation",
    "SymbolDefinition",
    "TextBoxAnnotation",
    "new_annotation_id",
]


def new_annotation_id() -> str:
    """生成一个稳定的标注 id。写进 KML 后要能重复识别，因此不用自增序号。"""
    return uuid.uuid4().hex[:12]


class AnchorCorner(Enum):
    """
    图幅锚定的九个位置。

    用九宫格而不是任意像素偏移：换导出尺寸时九宫格能自动跟着走，
    而固定像素偏移在小图上会跑到画外。需要微调时再叠 :attr:`TextBoxAnnotation.offset`
    """

    TOP_LEFT = "top-left"
    TOP_CENTER = "top-center"
    TOP_RIGHT = "top-right"
    MIDDLE_LEFT = "middle-left"
    CENTER = "center"
    MIDDLE_RIGHT = "middle-right"
    BOTTOM_LEFT = "bottom-left"
    BOTTOM_CENTER = "bottom-center"
    BOTTOM_RIGHT = "bottom-right"

    @property
    def is_top(self) -> bool:
        """贴着上边。"""
        return self.value.startswith("top")

    @property
    def is_bottom(self) -> bool:
        """贴着下边。"""
        return self.value.startswith("bottom")

    @property
    def is_left(self) -> bool:
        """贴着左边。"""
        return self.value.endswith("left")

    @property
    def is_right(self) -> bool:
        """贴着右边。"""
        return self.value.endswith("right")

    @property
    def horizontal(self) -> float:
        """水平归一化位置：0 左、0.5 中、1 右。"""
        if self.is_left:
            return 0.0
        if self.is_right:
            return 1.0
        return 0.5

    @property
    def vertical(self) -> float:
        """垂直归一化位置：0 上、0.5 中、1 下。"""
        if self.is_top:
            return 0.0
        if self.is_bottom:
            return 1.0
        return 0.5


@dataclass(frozen=True, slots=True)
class SymbolDefinition:
    """
    一种可在画布上落点的符号。

    内置符号用 SVG 路径直接画，不依赖外部文件；自定义符号引用用户上传的图片，
    ``image_path`` 指向本地文件（存放在应用数据目录，跟着符号一起被复制）。
    """

    key: str
    """稳定标识，写进 KML 时需要它来还原是哪个符号。自定义符号用 ``custom-<id>``。"""

    label: str
    """图例里显示的中文名，例如「项目部」。"""

    color: str = "#1565C0"
    """主色。用于图例线条与缺省填充，也是编辑面板的色块。"""

    icon: str = "marker"
    """内置图标名。见 :data:`fx.features.map.infrastructure.map_annotations.symbols.BUILTIN_ICONS`。"""

    image_path: str | None = None
    """自定义符号的图片绝对路径。``None`` 表示用内置图标绘制。"""

    size_px: int = 34
    """图标在画布上的短边像素。"""

    @property
    def is_custom(self) -> bool:
        """是否为用户上传的图片符号。"""
        return bool(self.image_path)


@dataclass(frozen=True, slots=True)
class PinAnnotation:
    """一个钉在经纬度上的符号实例。"""

    id: str
    """标注唯一 id，写进 KML 后用于重复识别。"""

    symbol_key: str
    """引用的符号 key。符号被删时不删实例，改为回退图标并告警。"""

    lon: float
    """经度，WGS84。"""

    lat: float
    """纬度，WGS84。"""

    label: str = ""
    """实例自己的名称。空串表示不显示文字。"""

    show_label: bool = True
    """是否在图标旁写名称。"""

    @property
    def position(self) -> tuple[float, float]:
        """``(经度, 纬度)`` 元组，便于传投影函数。"""
        return self.lon, self.lat

    def moved_to(self, lon: float, lat: float) -> PinAnnotation:
        """返回移动后的副本。不可变对象，拖拽时不就地修改。"""
        return replace(self, lon=lon, lat=lat)


@dataclass(frozen=True, slots=True)
class NorthArrowSpec:
    """
    图幅上的指北针。

    位置用相对图宽/图高的归一化坐标（箭头中心），换导出尺寸时仍贴在同一相对位置。
    朝向由渲染时的地图旋转角决定：箭头始终指向真北，与「走廊放平」等旋转对齐。
    """

    x: float = 0.92
    """箭头中心的水平比例：0 左、1 右。"""

    y: float = 0.08
    """箭头中心的垂直比例：0 上、1 下。"""

    size_px: int = 56
    """箭头外接圆直径（像素）。"""

    visible: bool = True
    """是否绘制。关掉后仍保留位置，便于再次打开。"""

    def moved_to(self, x: float, y: float) -> NorthArrowSpec:
        """拖放到新位置后的副本，坐标夹在 [0, 1]。"""
        return replace(self, x=max(0.0, min(1.0, x)), y=max(0.0, min(1.0, y)))


@dataclass(frozen=True, slots=True)
class LineAnnotation:
    """图上画的折线（两点即直线），顶点为 WGS84 经纬度。"""

    id: str
    """标注唯一 id。"""

    vertices: tuple[tuple[float, float], ...]
    """``(经度, 纬度)`` 顶点序列，至少两点。"""

    label: str = ""
    """可选名称；空串时导出可用量距文字。"""

    color: str = "#C62828"
    """线色。"""

    width_px: float = 2.0
    """线宽（像素）。"""

    show_length: bool = True
    """是否在中点旁显示大地线长度。"""

    curve: bool = False
    """是否按曲线补画。顶点已经是平滑后的点列，绘制仍按折线连。"""

    visible: bool = True
    """是否画在图上。名称树关掉这一条时，预览和成品都不再画。"""

    @property
    def is_valid(self) -> bool:
        """至少两个不同顶点才可画。"""
        return len(self.vertices) >= 2


@dataclass(frozen=True, slots=True)
class TextBoxAnnotation:
    """
    一个钉在图幅上的文本框。

    参考图左下角的「工程简要说明」用这个。标题与正文分开存，
    因为标题要单独放大加粗、单独配色，混在一段文本里就得自己解析样式标记。
    """

    id: str
    """标注唯一 id。"""

    title: str = ""
    """标题，如「工程简要说明」。空串表示无标题。"""

    body: str = ""
    """正文，支持换行。"""

    corner: AnchorCorner = AnchorCorner.BOTTOM_LEFT
    """吸附在九宫格的哪个位置。"""

    offset_x: float = 0.0
    """在吸附位置基础上的额外像素偏移，向右为正。微调用。"""

    offset_y: float = 0.0
    """额外像素偏移，向下为正。"""

    width_px: int = 420
    """文本框宽度。高度按内容自动计算。"""

    font_px: int = 13
    """正文字号。"""

    title_px: int = 15
    """标题字号。"""

    title_color: str = "#E65100"
    """标题颜色。参考图里是橙色。"""

    body_color: str = "#212121"
    """正文颜色。"""

    background: str = "#FFFFFF"
    """底色。``"transparent"`` 表示不加底。"""

    border: bool = True
    """是否画细边框。"""


@dataclass(slots=True)
class AnnotationDocument:
    """
    一份地图上的全部标注。

    与 :class:`~fx.features.map.infrastructure.ovital.model.MapDocument` 是并列关系：一个管地图内容，
    一个管用户在图上加的东西。分开存的原因是可写回性——地图内容写回 KML 要原样保留，
    标注是我们自己的格式，改坏了也不影响地图。
    """

    pins: list[PinAnnotation] = field(default_factory=list)
    """钉在经纬度上的符号，按添加顺序。"""

    texts: list[TextBoxAnnotation] = field(default_factory=list)
    """钉在图幅上的文本框。"""

    lines: list[LineAnnotation] = field(default_factory=list)
    """图上折线 / 直线。"""

    north_arrow: NorthArrowSpec | None = None
    """指北针。``None`` 表示未放置；导出与预览均不画。"""

    legend_corner: AnchorCorner = AnchorCorner.BOTTOM_RIGHT
    """图例表格吸附位置。参考图里在右下角。"""

    legend_visible: bool = True
    """是否在导出图里画图例表格。"""

    legend_title: str = "图例"
    """图例表格标题。"""

    def find_pin(self, annotation_id: str) -> PinAnnotation | None:
        """按 id 查图钉。找不到返回 ``None``。"""
        for pin in self.pins:
            if pin.id == annotation_id:
                return pin
        return None

    def find_text(self, annotation_id: str) -> TextBoxAnnotation | None:
        """按 id 查文本框。"""
        for box in self.texts:
            if box.id == annotation_id:
                return box
        return None

    def find_line(self, annotation_id: str) -> LineAnnotation | None:
        """按 id 查折线。"""
        for line in self.lines:
            if line.id == annotation_id:
                return line
        return None

    def replace_pin(self, pin: PinAnnotation) -> None:
        """用新值替换同 id 的图钉。id 不存在时追加。"""
        for index, existing in enumerate(self.pins):
            if existing.id == pin.id:
                self.pins[index] = pin
                return
        self.pins.append(pin)

    def replace_text(self, box: TextBoxAnnotation) -> None:
        """用新值替换同 id 的文本框。id 不存在时追加。"""
        for index, existing in enumerate(self.texts):
            if existing.id == box.id:
                self.texts[index] = box
                return
        self.texts.append(box)

    def replace_line(self, line: LineAnnotation) -> None:
        """用新值替换同 id 的折线。id 不存在时追加。"""
        for index, existing in enumerate(self.lines):
            if existing.id == line.id:
                self.lines[index] = line
                return
        self.lines.append(line)

    def remove(self, annotation_id: str) -> bool:
        """删除一个标注（图钉、文本框或折线）。删掉了返回 ``True``。"""
        before = len(self.pins) + len(self.texts) + len(self.lines)
        self.pins = [pin for pin in self.pins if pin.id != annotation_id]
        self.texts = [box for box in self.texts if box.id != annotation_id]
        self.lines = [line for line in self.lines if line.id != annotation_id]
        return len(self.pins) + len(self.texts) + len(self.lines) != before

    @property
    def is_empty(self) -> bool:
        """一个标注都没有（不含指北针）。导出时可以据此跳过要素标注层。"""
        return not self.pins and not self.texts and not self.lines

    @property
    def pin_count(self) -> int:
        """图钉数量。"""
        return len(self.pins)

    def used_symbol_keys(self) -> list[str]:
        """
        实际用到的符号 key，按首次出现顺序。

        图例只列**画布上真有的**符号。列出所有已定义符号是常见事故：
        用户定义了十种班组，图上只放了两种，图例却印十行。
        """
        seen: list[str] = []
        for pin in self.pins:
            if pin.symbol_key not in seen:
                seen.append(pin.symbol_key)
        return seen
