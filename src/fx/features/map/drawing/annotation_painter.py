"""在 ``QPainter`` 上绘制标注。预览画布与导出图共用这一套画法。

## 为什么必须共用

预览一套、导出一套，最终一定会出现「屏幕上图标在河边、导出图里跑到河里」。
参考图是要贴进 Word 的成品，尺寸和预览窗口不同，任何两套实现都会放大成事故。

因此本模块只接受两个东西：一个已经设置好的 ``QPainter``，一个把**世界坐标
（墨卡托米）映射到当前绘制坐标**的函数。画布传进来的映射是「世界 → 屏幕」，
导出图传「世界 → 图幅像素」。其余逻辑完全一致。

## 图标尺寸

全部按**输出像素**给定，不随缩放变化。参数 ``scale_hint`` 只用来微调：
导出图比预览窗口大很多，同样 34 像素在 1600 宽的报告插图里偏小，
在 900 宽的窗口里又刚好。``scale_hint`` 就是「当前绘制平面相对基准的倍数」。
"""

from __future__ import annotations

import math
from collections.abc import Callable
from dataclasses import replace

from PySide6.QtCore import QPointF, QRectF, Qt
from PySide6.QtGui import (
    QColor,
    QFont,
    QFontMetrics,
    QImage,
    QPainter,
    QPainterPath,
    QPen,
    QPixmap,
)

from fx.features.map.infrastructure.map_annotations.geodesy import format_distance_m, path_length_m
from fx.features.map.infrastructure.map_annotations.model import (
    AnchorCorner,
    AnnotationDocument,
    LineAnnotation,
    NorthArrowSpec,
    PinAnnotation,
    SymbolDefinition,
    TextBoxAnnotation,
)

__all__ = [
    "draw_legend_table",
    "draw_north_arrow",
    "north_arrow_padding",
    "legend_north_arrow_layout",
    "draw_pin",
    "draw_text_box",
    "icon_geometry",
    "north_arrow_center",
    "length_label_rect",
    "paint_lines",
    "paint_north_arrow",
    "paint_pins",
    "paint_text_boxes",
    "symbol_pixmap",
    "builtin_icon_name",
]

#: 名称文字与图标的间距（像素）。
_LABEL_GAP_PX = 4.0
#: 名称字号相对图标尺寸的比例。
_LABEL_FONT_RATIO = 0.42
#: 名称最小/最大字号，避免极端尺寸下读不清或占满屏。
_LABEL_FONT_MIN = 9
_LABEL_FONT_MAX = 18
#: 文本框内边距与行距。
_BOX_PADDING = 10.0
_BOX_LINE_SPACING = 1.35
#: 图例表格的行高与内边距。
_LEGEND_ROW_HEIGHT = 22.0
_LEGEND_PADDING = 10.0
_LEGEND_TITLE_SIZE = 14
_LEGEND_FONT_SIZE = 12
#: 图例距图幅边缘的距离。
_LEGEND_MARGIN = 16.0

_WHITE = QColor(255, 255, 255)
_LABEL_HALO = QColor(255, 255, 255, 230)
_LABEL_TEXT = QColor("#212121")
_BORDER = QColor(160, 160, 160)


# --------------------------------------------------------------- 内置图标


_BUILTIN_ICON_BY_KEY = {
    "office": "office",
    "material": "forklift",
    "forklift": "forklift",
    "team": "house",
    "house": "house",
    "star": "star",
    "key-point": "star",
    "start": "flag",
    "tower": "tower",
    "note": "marker",
    "warning": "warning",
}
"""符号库 key → 内置几何名。自定义图丢失时按这个退回，避免材料站变成圆点。"""


def builtin_icon_name(symbol: SymbolDefinition) -> str:
    """自定义图不可用时，选回这个符号原来的内置几何。"""
    icon = (symbol.icon or "").strip()
    if icon and icon != "custom":
        return icon
    return _BUILTIN_ICON_BY_KEY.get(symbol.key, "marker")


def icon_geometry(icon: str, rect: QRectF, color: QColor) -> list[tuple[QPainterPath, QColor, bool]]:
    """
    生成一个内置图标的绘制指令。

    每个元素是 ``(路径, 填充色, 是否描边)``。把图形算成路径而不是硬编码绘制调用，
    是为了让画布、导出、图例三处能用同一份几何——图例里的小图标必须和画布上
    一模一样，否则用户对不上号。

    参数:
        icon: 内置图标名。不认识时退化成圆点。
        rect: 绘制区域。
        color: 主色。

    返回:
        绘制指令列表，按顺序画。
    """
    left, top = rect.left(), rect.top()
    width, height = rect.width(), rect.height()
    cx, cy = left + width / 2, top + height / 2
    dark = QColor(color).darker(135)
    light = QColor(color).lighter(125)

    if icon == "house":
        # 屋顶三角 + 屋身 + 门。参考图里施工班组的小房子。
        roof = QPainterPath()
        roof.moveTo(left + width * 0.05, top + height * 0.42)
        roof.lineTo(cx, top + height * 0.06)
        roof.lineTo(left + width * 0.95, top + height * 0.42)
        roof.closeSubpath()
        body = QPainterPath()
        body.addRect(
            QRectF(
                left + width * 0.20,
                top + height * 0.40,
                width * 0.60,
                height * 0.54,
            )
        )
        door = QPainterPath()
        door.addRect(
            QRectF(
                left + width * 0.42,
                top + height * 0.62,
                width * 0.16,
                height * 0.32,
            )
        )
        return [
            (roof, dark, True),
            (body, light, True),
            (door, dark, False),
        ]

    if icon == "office":
        # 两层楼 + 窗户。项目部比班组"正式"一点，用方正的楼体。
        building = QPainterPath()
        building.addRect(QRectF(left + width * 0.16, top + height * 0.20, width * 0.68, height * 0.72))
        paths: list[tuple[QPainterPath, QColor, bool]] = [(building, light, True)]
        for row in range(2):
            for col in range(2):
                window = QPainterPath()
                window.addRect(
                    QRectF(
                        left + width * (0.28 + col * 0.26),
                        top + height * (0.32 + row * 0.28),
                        width * 0.16,
                        height * 0.16,
                    )
                )
                paths.append((window, dark, False))
        base = QPainterPath()
        base.moveTo(left + width * 0.08, top + height * 0.92)
        base.lineTo(left + width * 0.92, top + height * 0.92)
        paths.append((base, dark, True))
        return paths

    if icon == "forklift":
        # 车身 + 货叉 + 两个轮子。材料站用。
        body = QPainterPath()
        body.addRect(QRectF(left + width * 0.10, top + height * 0.46, width * 0.44, height * 0.30))
        mast = QPainterPath()
        mast.addRect(QRectF(left + width * 0.54, top + height * 0.20, width * 0.10, height * 0.56))
        fork = QPainterPath()
        fork.addRect(QRectF(left + width * 0.64, top + height * 0.66, width * 0.26, height * 0.10))
        wheel_left = QPainterPath()
        wheel_left.addEllipse(QPointF(left + width * 0.24, top + height * 0.82), width * 0.10, height * 0.10)
        wheel_right = QPainterPath()
        wheel_right.addEllipse(QPointF(left + width * 0.46, top + height * 0.82), width * 0.10, height * 0.10)
        return [
            (body, color, True),
            (mast, dark, True),
            (fork, dark, True),
            (wheel_left, QColor("#37474F"), False),
            (wheel_right, QColor("#37474F"), False),
        ]

    if icon == "star":
        path = QPainterPath()
        outer = min(width, height) / 2
        inner = outer * 0.42
        for index in range(10):
            radius = outer if index % 2 == 0 else inner
            angle = -math.pi / 2 + index * math.pi / 5
            point = QPointF(cx + radius * math.cos(angle), cy + radius * math.sin(angle))
            if index == 0:
                path.moveTo(point)
            else:
                path.lineTo(point)
        path.closeSubpath()
        return [(path, color, True)]

    if icon == "flag":
        pole = QPainterPath()
        pole.moveTo(left + width * 0.28, top + height * 0.10)
        pole.lineTo(left + width * 0.28, top + height * 0.92)
        cloth = QPainterPath()
        cloth.moveTo(left + width * 0.28, top + height * 0.14)
        cloth.lineTo(left + width * 0.86, top + height * 0.28)
        cloth.lineTo(left + width * 0.28, top + height * 0.44)
        cloth.closeSubpath()
        return [(pole, dark, True), (cloth, color, True)]

    if icon == "tower":
        # 输电铁塔：两条斜腿 + 横担。
        legs = QPainterPath()
        legs.moveTo(left + width * 0.18, top + height * 0.92)
        legs.lineTo(cx, top + height * 0.10)
        legs.lineTo(left + width * 0.82, top + height * 0.92)
        arm_top = QPainterPath()
        arm_top.moveTo(left + width * 0.22, top + height * 0.36)
        arm_top.lineTo(left + width * 0.78, top + height * 0.36)
        arm_mid = QPainterPath()
        arm_mid.moveTo(left + width * 0.30, top + height * 0.58)
        arm_mid.lineTo(left + width * 0.70, top + height * 0.58)
        return [(legs, color, True), (arm_top, color, True), (arm_mid, color, True)]

    if icon == "warning":
        triangle = QPainterPath()
        triangle.moveTo(cx, top + height * 0.10)
        triangle.lineTo(left + width * 0.92, top + height * 0.86)
        triangle.lineTo(left + width * 0.08, top + height * 0.86)
        triangle.closeSubpath()
        return [(triangle, color, True)]

    # marker 及未知图标：圆点 + 描边，永远能画出来。
    dot = QPainterPath()
    dot.addEllipse(QPointF(cx, cy), min(width, height) * 0.36, min(width, height) * 0.36)
    return [(dot, color, True)]


def _paint_symbol(painter: QPainter, symbol: SymbolDefinition, anchor: QPointF, size: float) -> None:
    """
    在 ``anchor`` 处画一个符号。

    锚点取图标**中心**（不是底部尖角）。参考图里的图标是贴在村名圆圈旁边的，
    中心锚定更符合那种摆法，也避免缩放时图标看起来"跳一下"。
    """
    rect = QRectF(anchor.x() - size / 2, anchor.y() - size / 2, size, size)
    if symbol.image_path:
        # 导出在后台线程里跑，QPixmap 可能建不出来。先走 QImage，和图例同一条路。
        image = QImage(symbol.image_path)
        if not image.isNull():
            fitted = image.scaled(
                max(1, int(size)),
                max(1, int(size)),
                Qt.AspectRatioMode.KeepAspectRatio,
                Qt.TransformationMode.SmoothTransformation,
            )
            painter.drawImage(
                QRectF(
                    anchor.x() - fitted.width() / 2,
                    anchor.y() - fitted.height() / 2,
                    fitted.width(),
                    fitted.height(),
                ),
                fitted,
            )
            return
    color = QColor(symbol.color)
    painter.save()
    painter.setPen(Qt.PenStyle.NoPen)
    for path, fill, outlined in icon_geometry(builtin_icon_name(symbol), rect, color):
        if outlined:
            painter.setPen(QPen(fill.darker(150), max(size * 0.045, 0.8)))
        else:
            painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(fill)
        painter.drawPath(path)
    painter.restore()


_pixmap_cache: dict[tuple[str, int], QPixmap] = {}


def symbol_pixmap(symbol: SymbolDefinition, size: int) -> QPixmap:
    """
    把自定义符号渲染成指定边长的位图，带缓存。

    缓存键带上路径与尺寸：用户换了图片文件而 key 不变时（理论上不会，因为 key 是内容哈希），
    这里也会因为 ``image_path`` 变了而重新加载。

    参数:
        symbol: 符号定义。
        size: 目标边长像素。

    返回:
        位图。加载失败时返回空 ``QPixmap``，调用方应退回内置图标。
    """
    if not symbol.image_path:
        return QPixmap()
    key = (symbol.image_path, size)
    cached = _pixmap_cache.get(key)
    if cached is not None:
        return cached
    image = QImage(symbol.image_path)
    if image.isNull():
        return QPixmap()
    scaled = image.scaled(
        size,
        size,
        Qt.AspectRatioMode.KeepAspectRatio,
        Qt.TransformationMode.SmoothTransformation,
    )
    pixmap = QPixmap.fromImage(scaled)
    _pixmap_cache[key] = pixmap
    return pixmap


def _draw_label(painter: QPainter, text: str, anchor: QPointF, size: float, *, bold: bool = False) -> None:
    """在图标下方写名称，带白边保证压在深色底图上仍可读。"""
    if not text:
        return
    font = QFont(painter.font())
    font.setPixelSize(int(max(_LABEL_FONT_MIN, min(_LABEL_FONT_MAX, size * _LABEL_FONT_RATIO))))
    font.setBold(bold)
    painter.save()
    painter.setFont(font)
    metrics = QFontMetrics(font)
    width = metrics.horizontalAdvance(text)
    origin = QPointF(anchor.x() - width / 2, anchor.y() + size / 2 + _LABEL_GAP_PX + metrics.ascent())
    painter.setPen(_LABEL_HALO)
    for dx, dy in ((-1, 0), (1, 0), (0, -1), (0, 1)):
        painter.drawText(origin + QPointF(dx, dy), text)
    painter.setPen(_LABEL_TEXT)
    painter.drawText(origin, text)
    painter.restore()


# --------------------------------------------------------------- 对外绘制


def draw_pin(
    painter: QPainter,
    pin: PinAnnotation,
    symbol: SymbolDefinition,
    anchor: QPointF,
    *,
    scale_hint: float = 1.0,
    selected: bool = False,
) -> None:
    """
    画一个图钉。

    参数:
        painter: 已设置好的画笔。
        pin: 图钉数据。
        symbol: 解析后的符号。调用方用 ``SymbolLibrary.fallback()`` 保证不为 ``None``。
        anchor: 图标中心在**当前绘制坐标系**中的位置。
        scale_hint: 输出尺寸相对基准的比例。导出图较大时用它把图标放大一点。
        selected: 是否画选中框。
    """
    size = symbol.size_px * scale_hint
    if selected:
        painter.save()
        painter.setPen(QPen(QColor("#C62828"), 2.0, Qt.PenStyle.DashLine))
        painter.setBrush(Qt.BrushStyle.NoBrush)
        radius = size * 0.75
        painter.drawRect(QRectF(anchor.x() - radius, anchor.y() - radius, radius * 2, radius * 2))
        painter.restore()
    _paint_symbol(painter, symbol, anchor, size)
    if pin.show_label and pin.label:
        _draw_label(painter, pin.label, anchor, size)


def paint_pins(
    painter: QPainter,
    pins: list[PinAnnotation],
    symbols: Callable[[str], SymbolDefinition],
    project: Callable[[float, float], QPointF],
    *,
    scale_hint: float = 1.0,
    selected_id: str = "",
    name_visibility=None,  # noqa: ANN001
) -> int:
    """
    画一批图钉。

    参数:
        painter: 已设置好的画笔。
        pins: 图钉列表。
        symbols: ``key -> 符号`` 的解析函数。传 ``SymbolLibrary.fallback``
            可以保证缺失符号也画得出来。
        project: ``(经度, 纬度) -> 绘制坐标`` 的映射函数。画布传屏幕映射，
            导出传图幅映射——这是两处唯一不同的地方。
        scale_hint: 输出尺寸相对基准的比例。
        selected_id: 选中的图钉 id。
        name_visibility: 共用的名称显隐。没传时只看图钉自己的 ``show_label``。

    返回:
        实际画出的数量。
    """
    drawn = 0
    painter.save()
    for pin in pins:
        anchor = project(pin.lon, pin.lat)
        if anchor is None:
            continue
        shown = pin
        if name_visibility is not None and not name_visibility.pin_name_visible(
            pin.id, show_label=pin.show_label
        ):
            shown = replace(pin, show_label=False)
        draw_pin(
            painter,
            shown,
            symbols(pin.symbol_key),
            anchor,
            scale_hint=scale_hint,
            selected=pin.id == selected_id,
        )
        drawn += 1
    painter.restore()
    return drawn


def _anchor_point(corner: AnchorCorner, frame: QRectF, offset: QPointF) -> QPointF:
    """
    九宫格锚点在图幅内的坐标。

    ``offset`` 是相对吸附位置的额外偏移。靠右和靠下时偏移方向会反过来，
    这样「往内挪一点」在四个角都是同一个方向，符合直觉。
    """
    x = frame.left() + frame.width() * corner.horizontal
    y = frame.top() + frame.height() * corner.vertical
    sign_x = -1.0 if corner.is_right else 1.0
    sign_y = -1.0 if corner.is_bottom else 1.0
    if corner.horizontal == 0.5:
        sign_x = 1.0
    if corner.vertical == 0.5:
        sign_y = 1.0
    return QPointF(x + offset.x() * sign_x, y + offset.y() * sign_y)


def _wrap_text(text: str, metrics: QFontMetrics, max_width: float) -> list[str]:
    """
    按像素宽度折行。中文没有空格，只能逐字累加。

    英文单词会被整体搬到下一行，避免 ``construct`` 被切成 ``constr`` / ``uct``。
    """
    lines: list[str] = []
    for paragraph in text.split("\n"):
        if not paragraph:
            lines.append("")
            continue
        current = ""
        for char in paragraph:
            candidate = current + char
            if metrics.horizontalAdvance(candidate) <= max_width or not current:
                current = candidate
                continue
            lines.append(current)
            current = char
        if current:
            lines.append(current)
    return lines


def draw_text_box(painter: QPainter, box: TextBoxAnnotation, frame: QRectF, *, scale_hint: float = 1.0) -> QRectF:
    """
    画一个文本框，返回它实际占用的矩形。

    参数:
        painter: 已设置好的画笔。
        box: 文本框数据。
        frame: 可用的图幅范围（导出图整幅，画布整个视口）。
        scale_hint: 输出尺寸相对基准的比例。

    返回:
        文本块在绘制平面上的实际外接矩形。图例排版需要避开它。
    """
    font_px = max(int(box.font_px * scale_hint), 7)
    title_px = max(int(box.title_px * scale_hint), 8)
    width = box.width_px * scale_hint

    body_font = QFont(painter.font())
    body_font.setPixelSize(font_px)
    body_metrics = QFontMetrics(body_font)

    title_font = QFont(painter.font())
    title_font.setPixelSize(title_px)
    title_font.setBold(True)
    title_metrics = QFontMetrics(title_font)

    inner_width = max(width - _BOX_PADDING * 2, 40.0)
    body_lines = _wrap_text(box.body, body_metrics, inner_width) if box.body else []
    line_height = body_metrics.height() * _BOX_LINE_SPACING

    height = _BOX_PADDING * 2
    if box.title:
        height += title_metrics.height() + 6
    height += line_height * len(body_lines)

    anchor = _anchor_point(box.corner, frame, QPointF(box.offset_x, box.offset_y))
    left = anchor.x() if box.corner.is_left or box.corner.horizontal == 0.5 else anchor.x() - width
    if box.corner.horizontal == 0.5:
        left = anchor.x() - width / 2
    top = anchor.y() if box.corner.is_top or box.corner.vertical == 0.5 else anchor.y() - height
    if box.corner.vertical == 0.5:
        top = anchor.y() - height / 2

    rect = QRectF(left, top, width, height)

    painter.save()
    if box.background.lower() != "transparent":
        painter.setBrush(QColor(box.background))
        painter.setPen(QPen(_BORDER, 1.0) if box.border else Qt.PenStyle.NoPen)
        painter.drawRect(rect)

    cursor_y = top + _BOX_PADDING
    if box.title:
        painter.setFont(title_font)
        painter.setPen(QColor(box.title_color))
        cursor_y += title_metrics.ascent()
        painter.drawText(QPointF(left + _BOX_PADDING, cursor_y), box.title)
        # 标题下划一条线，和参考图的橙色下划线一致。
        cursor_y += title_metrics.descent() + 4
        painter.setPen(QPen(QColor(box.title_color), 1.2))
        painter.drawLine(
            QPointF(left + _BOX_PADDING, cursor_y),
            QPointF(left + width - _BOX_PADDING, cursor_y),
        )
        cursor_y += 6

    painter.setFont(body_font)
    painter.setPen(QColor(box.body_color))
    for line in body_lines:
        cursor_y += body_metrics.ascent()
        painter.drawText(QPointF(left + _BOX_PADDING, cursor_y), line)
        cursor_y += body_metrics.descent() + (line_height - body_metrics.height())
    painter.restore()
    return rect


def paint_text_boxes(
    painter: QPainter,
    boxes: list[TextBoxAnnotation],
    frame: QRectF,
    *,
    scale_hint: float = 1.0,
) -> list[QRectF]:
    """
    画一批文本框，返回各自占用的矩形。

    返回矩形是为了让图例能避开它们——图例和说明框都贴角，容易撞在一起。
    """
    return [draw_text_box(painter, box, frame, scale_hint=scale_hint) for box in boxes]


def draw_legend_table(
    painter: QPainter,
    document: AnnotationDocument,
    symbols: Callable[[str], SymbolDefinition],
    frame: QRectF,
    *,
    scale_hint: float = 1.0,
    avoid: list[QRectF] | None = None,
) -> QRectF | None:
    """
    画图例表格：只列画布上**实际存在**的符号。

    参数:
        painter: 已设置好的画笔。
        document: 标注文档。用它取 ``used_symbol_keys()`` 与图例设置。
        symbols: ``key -> 符号`` 的解析函数。
        frame: 可用图幅范围。
        scale_hint: 输出尺寸相对基准的比例。
        avoid: 需要避开的矩形（文本框占用的区域）。重叠时图例往上挪。

    返回:
        图例表格占用的矩形。没画时返回 ``None``。
    """
    if not document.legend_visible:
        return None
    keys = document.used_symbol_keys()
    if not keys:
        return None

    title_font = QFont(painter.font())
    title_font.setPixelSize(int(_LEGEND_TITLE_SIZE * scale_hint))
    title_font.setBold(True)
    title_metrics = QFontMetrics(title_font)

    row_font = QFont(painter.font())
    row_font.setPixelSize(int(_LEGEND_FONT_SIZE * scale_hint))
    row_metrics = QFontMetrics(row_font)

    row_height = _LEGEND_ROW_HEIGHT * scale_hint
    padding = _LEGEND_PADDING * scale_hint
    icon_size = 18.0 * scale_hint

    labels = [symbols(key).label for key in keys]
    text_width = max(row_metrics.horizontalAdvance(label) for label in labels)
    box_width = max(text_width + icon_size + padding * 3, title_metrics.horizontalAdvance(document.legend_title) + padding * 2)
    box_height = padding * 2 + title_metrics.height() + row_height * len(keys)

    margin = _LEGEND_MARGIN * scale_hint
    corner = document.legend_corner
    left = frame.left() + margin if corner.is_left else frame.right() - box_width - margin
    top = frame.top() + margin if corner.is_top else frame.bottom() - box_height - margin
    if corner.horizontal == 0.5:
        left = frame.center().x() - box_width / 2
    if corner.vertical == 0.5:
        top = frame.center().y() - box_height / 2

    # 和图例撞上时往上挪，直到不重叠。只挪有限次，避免死循环。
    for _attempt in range(6):
        rect = QRectF(left, top, box_width, box_height)
        if not avoid or not any(rect.intersects(item) for item in avoid):
            break
        top -= box_height + margin
    rect = QRectF(left, top, box_width, box_height)

    painter.save()
    painter.setBrush(QColor(255, 255, 255, 235))
    painter.setPen(QPen(_BORDER, 1.0))
    painter.drawRect(rect)

    painter.setFont(title_font)
    painter.setPen(_LABEL_TEXT)
    painter.drawText(
        QPointF(rect.left() + padding, rect.top() + padding + title_metrics.ascent()),
        document.legend_title,
    )

    cursor_y = rect.top() + padding + title_metrics.height()
    for key, label in zip(keys, labels, strict=True):
        center_y = cursor_y + row_height / 2
        symbol = symbols(key)
        icon_rect = QRectF(rect.left() + padding, center_y - icon_size / 2, icon_size, icon_size)
        _paint_symbol(painter, symbol, icon_rect.center(), icon_size)
        painter.setFont(row_font)
        painter.setPen(_LABEL_TEXT)
        painter.drawText(
            QPointF(rect.left() + padding * 2 + icon_size, center_y + row_metrics.ascent() / 2 - 1),
            label,
        )
        cursor_y += row_height
    painter.restore()
    return rect


# --------------------------------------------------------------- 指北针 / 折线


def north_arrow_center(spec: NorthArrowSpec, frame: QRectF) -> QPointF:
    """指北针中心在图幅坐标系中的位置。"""
    return QPointF(
        frame.left() + spec.x * frame.width(),
        frame.top() + spec.y * frame.height(),
    )


def north_arrow_padding(size_px: float) -> float:
    """圆外留给 ``N`` 的边距。旋转后字会转到任意一侧，四周都要留出这一圈。"""
    # 字号下限与 draw_north_arrow 里保持一致，否则小图标会把字顶到圆上。
    font_px = max(9, int(size_px * 0.28))
    return size_px * 0.08 + font_px


def legend_north_arrow_layout(rect: QRectF) -> tuple[QPointF, float]:
    """
    图例格子里指北针的圆心和直径。

    圆外还要放下 ``N``。格子装不下时先缩小圆，再把「``N`` + 圆」整组放进格子中央。
    """
    side = min(rect.width(), rect.height())
    size = max(12.0, side * 0.78)
    for _ in range(16):
        if size + north_arrow_padding(size) + 1.0 <= side:
            break
        size *= 0.9
    size = max(10.0, min(size, side))
    reserve = north_arrow_padding(size)
    group = size + reserve
    top = rect.top() + max(0.0, (rect.height() - group) / 2)
    center = QPointF(rect.center().x(), top + reserve + size / 2)
    return center, size


def draw_north_arrow(
    painter: QPainter,
    center: QPointF,
    *,
    size_px: float,
    map_rotation_rad: float = 0.0,
    label_outside: bool = True,
) -> None:
    """
    画一枚经典指北针：白底圆 + 红/白双色箭头，尖端指向图上的真北。

    ``map_rotation_rad`` 是地图绕视口中心的逆时针旋转角（与 ``MapCamera.rotation`` 同号）。
    箭头本地坐标系「上」为北，因此再旋转 ``-map_rotation``，走廊放平后仍指真北。
    ``N`` 默认画在圆外、贴着北端，避免压住箭头。``label_outside=False`` 时把字收进圆内，给极小的图标用。
    """
    if size_px <= 4:
        return
    painter.save()
    painter.translate(center)
    painter.rotate(-math.degrees(map_rotation_rad))

    radius = size_px / 2
    painter.setPen(QPen(QColor(60, 60, 60), max(1.0, size_px * 0.04)))
    painter.setBrush(QColor(255, 255, 255, 230))
    painter.drawEllipse(QPointF(0, 0), radius, radius)

    tip_scale = 0.78 if label_outside else 0.34
    tip = QPointF(0, -radius * tip_scale)
    mid_left = QPointF(-radius * 0.28, radius * 0.08)
    mid_right = QPointF(radius * 0.28, radius * 0.08)
    tail = QPointF(0, radius * (0.72 if label_outside else 0.42))

    north = QPainterPath()
    north.moveTo(tip)
    north.lineTo(mid_right)
    north.lineTo(QPointF(0, 0))
    north.closeSubpath()
    painter.setBrush(QColor("#C62828"))
    painter.setPen(Qt.PenStyle.NoPen)
    painter.drawPath(north)

    south = QPainterPath()
    south.moveTo(tail)
    south.lineTo(mid_left)
    south.lineTo(QPointF(0, 0))
    south.closeSubpath()
    painter.setBrush(QColor("#ECEFF1"))
    painter.drawPath(south)

    font = QFont(painter.font())
    font.setBold(True)
    # 小于 9px 时 'N' 只有几个像素，抗锯齿后几乎没有实心笔画，图例里会看不清。
    font.setPixelSize(max(9, int(size_px * (0.28 if label_outside else 0.20))))
    painter.setFont(font)
    painter.setPen(QColor("#212121"))
    metrics = QFontMetrics(font)
    text_w = metrics.horizontalAdvance("N")
    if label_outside:
        baseline = -radius - size_px * 0.06 - metrics.descent()
    else:
        # 字的下沿停在缩短后的针尖上方，圆内也不再压住箭头。
        baseline = -radius * tip_scale - metrics.descent() - size_px * 0.02
    painter.drawText(QPointF(-text_w / 2, baseline), "N")
    painter.restore()


def paint_north_arrow(
    painter: QPainter,
    spec: NorthArrowSpec | None,
    frame: QRectF,
    *,
    map_rotation_rad: float = 0.0,
    scale_hint: float = 1.0,
) -> QRectF | None:
    """按规格画指北针；不可见或 ``None`` 时跳过。返回占用矩形。"""
    if spec is None or not spec.visible:
        return None
    size = max(24.0, spec.size_px * scale_hint)
    center = north_arrow_center(spec, frame)
    draw_north_arrow(painter, center, size_px=size, map_rotation_rad=map_rotation_rad)
    return QRectF(center.x() - size / 2, center.y() - size / 2, size, size)


def paint_lines(
    painter: QPainter,
    lines: list[LineAnnotation] | tuple[LineAnnotation, ...],
    project: Callable[[float, float], QPointF | None],
    *,
    scale_hint: float = 1.0,
    draft_vertices: list[tuple[float, float]] | None = None,
    draft_cursor: QPointF | None = None,
    draft_curve: bool = False,
    show_lengths: bool = True,
) -> None:
    """
    画已落库的折线，以及正在绘制的草稿段。

    ``project`` 把经纬度映到当前绘制平面（屏幕或图幅像素）。
    ``draft_curve`` 为真时，草稿先收成曲线再画，控制点仍标出来。
    ``show_lengths`` 为假时不写里程，线本身还在。
    """
    painter.save()
    for line in lines:
        if not line.is_valid or not line.visible:
            continue
        points = [project(lon, lat) for lon, lat in line.vertices]
        pts = [p for p in points if p is not None]
        if len(pts) < 2:
            continue
        pen = QPen(QColor(line.color), max(1.0, line.width_px * scale_hint))
        pen.setCapStyle(Qt.PenCapStyle.RoundCap)
        pen.setJoinStyle(Qt.PenJoinStyle.RoundJoin)
        painter.setPen(pen)
        for index in range(1, len(pts)):
            painter.drawLine(pts[index - 1], pts[index])
        if show_lengths and line.show_length:
            meters = path_length_m(line.vertices)
            mid = pts[len(pts) // 2]
            _paint_length_label(painter, mid, format_distance_m(meters), scale_hint, painter.font())

    if draft_vertices:
        control_pts = [project(lon, lat) for lon, lat in draft_vertices]
        control_pts = [p for p in control_pts if p is not None]
        draft_lonlat = list(draft_vertices)
        draft_pts = list(control_pts)
        if draft_curve and len(draft_lonlat) >= 2:
            from fx.features.map.infrastructure.map_annotations.curves import smooth_curve

            smoothed = smooth_curve(draft_lonlat)
            draft_pts = [project(lon, lat) for lon, lat in smoothed]
            draft_pts = [p for p in draft_pts if p is not None]
        if draft_cursor is not None:
            draft_pts = [*draft_pts, draft_cursor]
        if len(draft_pts) >= 2:
            pen = QPen(QColor("#1565C0"), 1.8 * scale_hint, Qt.PenStyle.DashLine)
            painter.setPen(pen)
            for index in range(1, len(draft_pts)):
                painter.drawLine(draft_pts[index - 1], draft_pts[index])
        for point in control_pts:
            painter.setBrush(QColor("#1565C0"))
            painter.setPen(Qt.PenStyle.NoPen)
            painter.drawEllipse(point, 3.5 * scale_hint, 3.5 * scale_hint)
    painter.restore()


def length_label_rect(
    anchor: QPointF,
    text: str,
    scale_hint: float,
    base_font: QFont | None = None,
) -> QRectF:
    """长度文字占用的矩形。点选和关闭都按这块区域判断。"""
    font = QFont(base_font) if base_font is not None else QFont()
    font.setPixelSize(max(9, int(11 * scale_hint)))
    metrics = QFontMetrics(font)
    width = metrics.horizontalAdvance(text) + 8
    height = metrics.height() + 4
    return QRectF(anchor.x() - width / 2, anchor.y() - height - 6, width, height)


def _paint_length_label(
    painter: QPainter,
    anchor: QPointF,
    text: str,
    scale_hint: float,
    base_font: QFont,
) -> None:
    """在折线旁画带白底的距离文字。"""
    font = QFont(base_font)
    font.setPixelSize(max(9, int(11 * scale_hint)))
    painter.setFont(font)
    rect = length_label_rect(anchor, text, scale_hint, base_font)
    painter.setPen(QPen(_BORDER, 1.0))
    painter.setBrush(QColor(255, 255, 255, 230))
    painter.drawRoundedRect(rect, 3, 3)
    painter.setPen(_LABEL_TEXT)
    painter.drawText(rect, int(Qt.AlignmentFlag.AlignCenter), text)
