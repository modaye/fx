"""图面上哪些是事实，哪些是用户编排。

事实（位置跟数据走，不能拖离真实坐标；可选中后 Delete 从图上删掉）：

* 底图影像
* 项目线路、河流、道路的几何
* 市/县、乡镇、地名的坐标

用户可编辑（不改变上面这些坐标）：

* 图例表本身的增删改，以及线条颜色/线宽、符号名称/图标
* 从图例拖到图上的设施
* 自由添加的文字
* 图名、说明、图例表格的位置
"""

from __future__ import annotations

import math
import re
from dataclasses import dataclass

import mercantile

from fx.features.map.domain.context import ContextCategory, category_spec
from fx.features.map.domain.projection import mercator_to_lonlat

__all__ = [
    "DEFAULT_LINE_WIDTH",
    "LEGEND_CELLS",
    "LEGEND_COLUMNS",
    "MARKER_SIZE",
    "PLACE_SIZE",
    "LegendCell",
    "LineStyle",
    "PlacedText",
    "SheetEdits",
    "SheetFacts",
    "SheetPlace",
    "SheetPolyline",
    "SheetView",
    "TextStyle",
    "canonical_marker_kind",
    "category_line_key",
    "cell_identity",
    "clone_legend_cells",
    "construction_visible_line_keys",
    "construction_visible_place_keys",
    "decode_legend_cells",
    "default_legend_label",
    "default_line_styles",
    "default_visible_line_keys",
    "default_visible_place_keys",
    "encode_legend_cells",
    "feature_style_key",
    "legend_cells_for_sheet",
    "legend_cells_or_default",
    "legend_includes_north",
    "line_feature_id",
    "line_visibility_choices",
    "lonlat_to_mercator",
    "marker_color",
    "marker_icon_name",
    "new_custom_legend_cell",
    "normalize_visible_line_keys",
    "normalize_visible_place_keys",
    "place_feature_id",
    "place_level",
    "place_mark_kind",
    "place_visibility_choices",
    "resolved_line_styles",
]

LEGEND_COLUMNS = 3
"""施工图例固定三列。"""

MARKER_SIZE = 28.0
"""用户拖上图的设施图标边长，单位是图像素。"""

PLACE_SIZE = 16.0
"""市县、乡镇标记的边长，单位是图像素。"""

FREE_TEXT_PX = 16
"""自由文字的默认字号。按预览图的像素记，保存时随图宽放大。"""

DEFAULT_LINE_WIDTH = 1.0
"""线条图例的默认宽度。用户可以再改，但一开始都是 1 像素。"""

_POWER_LINE = re.compile(
    r"(?:110|220|330|500|750|1000)\s*(?:kv|千伏)|kv|千伏",
    re.IGNORECASE,
)
"""名字里出现电压等级时，这条项目线用「110KV以上线路」的样式。塔号 NR110 不算电压。"""

_CITY_PLACES = frozenset({"city", "county"})
"""市、县。图例里是五角星。"""

_TOWN_PLACES = frozenset({"town", "suburb", "village", "hamlet", "isolated_dwellings"})
"""乡镇和地名。图例里是圆圈。"""

_VILLAGE_PLACES = frozenset({"suburb", "village", "hamlet", "isolated_dwellings"})
"""社区、村庄、居民点。施工图默认不画。"""

_LABEL_MARKER_KINDS = {
    "项目部": "office",
    "中心材料站": "material",
    "施工班组": "team",
}
"""图例名称对应的设施符号。旧表种类写错时，按名称改回符号库。"""


@dataclass(frozen=True, slots=True)
class LegendCell:
    """图例里的一格。``role`` 决定它能不能被拖到图上。"""

    kind: str
    """绘制用的符号名：``office`` / ``line`` / ``route`` / ``star`` / ``ring``。"""

    label: str
    """格子里的中文。"""

    role: str
    """``marker`` 可拖到图上；``place`` 和 ``line`` 的位置是事实，只能改线的样式。"""

    style_key: str = ""
    """线条样式的键。标记和地名没有。"""

    color: str = "#333333"
    """默认颜色。线条被改过之后以用户的值为准。"""

    width: float = 0.0
    """默认线宽，图像素。标记不用。"""


LEGEND_CELLS: tuple[LegendCell, ...] = (
    LegendCell("north", "指北针", "north", color="#C62828"),
    LegendCell("office", "项目部", "marker", color="#2f6f4e"),
    LegendCell("material", "中心材料站", "marker", color="#e0a100"),
    LegendCell("team", "施工班组", "marker", color="#d23b3b"),
    LegendCell("star", "市、县", "place", color="#d23b3b"),
    LegendCell("ring", "乡镇、地名", "place", color="#222222"),
    LegendCell("line", "110KV以上线路", "line", "kv", "#1d4e89", DEFAULT_LINE_WIDTH),
    LegendCell("route", "线路路径", "line", "route", "#d23b3b", DEFAULT_LINE_WIDTH),
    LegendCell("line", "高速公路", "line", "highway", "#E65100", DEFAULT_LINE_WIDTH),
    LegendCell("line", "国道", "line", "national", "#EF6C00", DEFAULT_LINE_WIDTH),
    LegendCell("line", "省道", "line", "provincial", "#F9A825", DEFAULT_LINE_WIDTH),
    LegendCell("line", "县道", "line", "county", "#8a8a8a", DEFAULT_LINE_WIDTH),
    LegendCell("line", "乡村路、土路", "line", "track", "#e0b000", DEFAULT_LINE_WIDTH),
    LegendCell("line", "河流", "line", "river", "#3d7ea6", DEFAULT_LINE_WIDTH),
    LegendCell("line", "溪流", "line", "stream", "#42A5F5", DEFAULT_LINE_WIDTH),
    LegendCell("line", "铁路", "line", "railway", "#424242", DEFAULT_LINE_WIDTH),
)
"""右下角图例的内置模板。预览里可以增删改，改过后不再引用这份常量。

``north``（指北针）是排版元素：只出现在导出/预览图例与图幅角上，
不会当作可拖到线路上的设施。
"""

_BUILT_IN_MARKER_KINDS = frozenset(
    {"north", "office", "material", "team", "forklift", "house", "star", "ring"}
)
"""内置符号。自定义图例要避开这些名字，免得和拖拽设施撞车。

``forklift`` / ``house`` 是旧图例留下的图标名，读入时会收成符号库的
``material`` / ``team``。
"""

_LEGACY_MARKER_KINDS = {"forklift": "material", "house": "team"}
"""旧图例种类 → 符号库 key。"""

_MARKER_ICONS = {
    "office": "office",
    "material": "forklift",
    "forklift": "forklift",
    "team": "house",
    "house": "house",
    "star": "star",
}
"""符号库 key 或旧图例种类 → 内置几何图标名。"""


def canonical_marker_kind(kind: str) -> str:
    """把旧图例种类收成符号库 key。已经是库内名称时原样返回。"""
    token = (kind or "").strip()
    return _LEGACY_MARKER_KINDS.get(token, token)


def marker_icon_name(kind: str) -> str:
    """图例/设施绘制用的内置图标名。"""
    token = canonical_marker_kind(kind)
    return _MARKER_ICONS.get(token, token)


def legend_includes_north(
    cells: tuple[LegendCell, ...] | list[LegendCell] | None = None,
) -> bool:
    """当前图例是否包含指北针项（决定导出图是否画指北针）。"""
    for cell in legend_cells_or_default(cells):
        if cell.kind == "north" or cell.role == "north":
            return True
    return False


@dataclass(frozen=True, slots=True)
class LineStyle:
    """一种线条的外观。几何不在这里。"""

    key: str
    label: str
    color: str
    width: float


def clone_legend_cells(cells: tuple[LegendCell, ...] | list[LegendCell] | None = None) -> list[LegendCell]:
    """复制一份可改的图例列表。``None`` 时用内置模板。"""
    source = LEGEND_CELLS if cells is None else _migrate_arterial_legend(cells)
    cloned: list[LegendCell] = []
    for cell in source:
        kind = canonical_marker_kind(cell.kind) if cell.role == "marker" else cell.kind
        cloned.append(LegendCell(kind, cell.label, cell.role, cell.style_key, cell.color, cell.width))
    return cloned


def _migrate_arterial_legend(
    cells: tuple[LegendCell, ...] | list[LegendCell],
) -> list[LegendCell]:
    """旧图例里的「国省道」拆成国道、省道两格，勾选才能分开。"""
    migrated: list[LegendCell] = []
    keys = {cell.style_key for cell in cells if cell.role == "line"}
    for cell in cells:
        if cell.role == "line" and cell.style_key == "arterial":
            if "national" not in keys:
                migrated.append(
                    LegendCell("line", "国道", "line", "national", cell.color or "#EF6C00", cell.width)
                )
                keys.add("national")
            if "provincial" not in keys:
                migrated.append(
                    LegendCell("line", "省道", "line", "provincial", "#F9A825", cell.width or DEFAULT_LINE_WIDTH)
                )
                keys.add("provincial")
            continue
        migrated.append(cell)
    return migrated


def legend_cells_or_default(
    cells: tuple[LegendCell, ...] | list[LegendCell] | None,
) -> tuple[LegendCell, ...]:
    """空或 ``None`` 时回落到内置图例。"""
    if not cells:
        return LEGEND_CELLS
    return tuple(_align_marker_kinds(_migrate_arterial_legend(cells)))


def legend_cells_for_sheet(
    cells: tuple[LegendCell, ...] | list[LegendCell] | None,
    *,
    visible_line_keys: tuple[str, ...] | list[str] | None,
    visible_place_keys: tuple[str, ...] | list[str] | None,
    north_visible: bool = True,
) -> tuple[LegendCell, ...]:
    """
    图例只列当前画出的对象。

    设施格始终保留。线条、地名和指北针跟着图层表的「画出」增减，
    避免图上已经关掉的国道、县道还印在图例里。
    """
    active = legend_cells_or_default(cells)
    lines = normalize_visible_line_keys(visible_line_keys, active)
    places = normalize_visible_place_keys(visible_place_keys)
    shown: list[LegendCell] = []
    for cell in active:
        if cell.role == "north" and not north_visible:
            continue
        if cell.role == "line" and cell.style_key and cell.style_key not in lines:
            continue
        if cell.role == "place":
            if cell.kind == "star" and "city" not in places:
                continue
            if cell.kind == "ring" and "town" not in places and "village" not in places:
                continue
        shown.append(cell)
    return tuple(shown)


def _align_marker_kinds(
    cells: tuple[LegendCell, ...] | list[LegendCell],
) -> list[LegendCell]:
    """按图例名称纠正设施符号，避免班组画成五角星、材料站画成房子。"""
    aligned: list[LegendCell] = []
    for cell in cells:
        kind = cell.kind
        if cell.role == "marker":
            kind = _LABEL_MARKER_KINDS.get(cell.label.strip(), canonical_marker_kind(kind))
        aligned.append(
            LegendCell(kind, cell.label, cell.role, cell.style_key, cell.color, cell.width)
        )
    return aligned


def cell_identity(cell: LegendCell) -> str:
    """
    图例格的稳定身份。

    线条用 ``style_key``，标记/地名用 ``kind``。增删改、命中测试都靠它。
    """
    if cell.role == "line" and cell.style_key:
        return f"line:{cell.style_key}"
    return f"{cell.role}:{cell.kind}"


def encode_legend_cells(cells: tuple[LegendCell, ...] | list[LegendCell]) -> tuple[tuple[str, str, str, str, str, float], ...]:
    """图例列表 → 可进 JSON / SheetEdits 的纯元组。"""
    return tuple(
        (cell.kind, cell.label, cell.role, cell.style_key, cell.color, float(cell.width))
        for cell in cells
    )


def decode_legend_cells(
    rows: tuple[tuple[str, str, str, str, str, float], ...] | list[object] | None,
) -> tuple[LegendCell, ...]:
    """存盘格式 → 图例列表。坏行丢掉；全空表示调用方应回落默认。"""
    if not rows:
        return ()
    cells: list[LegendCell] = []
    for item in rows:
        if not isinstance(item, (list, tuple)) or len(item) != 6:
            continue
        kind, label, role, style_key, color, width = item
        kind_text = str(kind).strip()
        role_text = str(role).strip()
        if role_text == "marker":
            kind_text = canonical_marker_kind(kind_text)
        if not kind_text or role_text not in {"marker", "place", "line", "north"}:
            continue
        try:
            width_value = float(width)
        except (TypeError, ValueError):
            width_value = DEFAULT_LINE_WIDTH if role_text == "line" else 0.0
        cells.append(
            LegendCell(
                kind_text,
                str(label).strip() or kind_text,
                role_text,
                str(style_key).strip(),
                str(color).strip() or "#333333",
                width_value if role_text == "line" else 0.0,
            )
        )
    return tuple(cells)


def new_custom_legend_cell(
    role: str,
    label: str,
    *,
    color: str = "#333333",
    width: float = DEFAULT_LINE_WIDTH,
    kind: str = "",
    existing: tuple[LegendCell, ...] | list[LegendCell] | None = None,
) -> LegendCell:
    """
    新建一格图例，自动分配不冲突的 ``kind`` / ``style_key``。

    参数:
        role: ``marker`` / ``place`` / ``line``。
        label: 显示名。
        color: 默认颜色。
        width: 线条默认线宽；标记忽略。
        kind: 可选符号名。空则自动生成。
        existing: 已有格子，用来避开重名。
    """
    if role not in {"marker", "place", "line"}:
        raise ValueError(f"不支持的图例角色: {role}")
    text = label.strip() or ("自定义线条" if role == "line" else "自定义符号")
    taken_kinds = {cell.kind for cell in (existing or ())}
    taken_keys = {cell.style_key for cell in (existing or ()) if cell.style_key}
    if role == "line":
        style_key = kind.strip() or _unique_token("custom_line", taken_keys | taken_kinds)
        return LegendCell("line", text, "line", style_key, color, max(float(width), 0.6))
    symbol = kind.strip()
    if not symbol or symbol in taken_kinds or symbol in _BUILT_IN_MARKER_KINDS:
        prefix = "custom_place" if role == "place" else "custom_marker"
        symbol = _unique_token(prefix, taken_kinds)
    return LegendCell(symbol, text, role, "", color, 0.0)


def _unique_token(prefix: str, taken: set[str]) -> str:
    """``prefix_1``、``prefix_2`` … 直到不撞名。"""
    index = 1
    while True:
        token = f"{prefix}_{index}"
        if token not in taken:
            return token
        index += 1


def default_line_styles(
    cells: tuple[LegendCell, ...] | list[LegendCell] | None = None,
) -> dict[str, LineStyle]:
    """每种线条图例的初始颜色和线宽。返回新字典，调用方可以改自己的那份。"""
    source = legend_cells_or_default(cells)
    return {
        cell.style_key: LineStyle(cell.style_key, cell.label, cell.color, cell.width)
        for cell in source
        if cell.role == "line" and cell.style_key
    }


def line_visibility_choices(
    cells: tuple[LegendCell, ...] | list[LegendCell] | None = None,
) -> tuple[tuple[str, str], ...]:
    """
    可单独开关的线条种类。

    含当前图例里的线。旧图例表还没有铁路格时，补上这一项，避免铁路没法勾选。
    """
    source = legend_cells_or_default(cells)
    choices = [
        (cell.style_key, cell.label)
        for cell in source
        if cell.role == "line" and cell.style_key
    ]
    if not any(key == "railway" for key, _label in choices):
        choices.append(("railway", "铁路"))
    return tuple(choices)


def default_visible_line_keys(
    cells: tuple[LegendCell, ...] | list[LegendCell] | None = None,
) -> tuple[str, ...]:
    """默认全部显示。"""
    return tuple(key for key, _label in line_visibility_choices(cells))


def normalize_visible_line_keys(
    keys: tuple[str, ...] | list[str] | None,
    cells: tuple[LegendCell, ...] | list[LegendCell] | None = None,
) -> frozenset[str]:
    """
    收成合法的可见线条集合。

    ``None`` 表示全部显示，兼容尚未写入勾选的旧调用。
    空列表表示一项都不画，取消最后一项时不能再弹回全部。
    自定义线条键若已在 ``keys`` 里，即使不在当前图例也保留，避免误藏。
    """
    allowed = {key for key, _label in line_visibility_choices(cells)}
    if keys is None:
        return frozenset(allowed)
    if not keys:
        return frozenset()
    expanded: set[str] = set()
    for key in keys:
        token = str(key)
        if token == "road":
            expanded.update({"highway", "national", "provincial", "arterial", "county", "road"})
            continue
        if token == "arterial":
            expanded.update({"national", "provincial", "arterial"})
            continue
        expanded.add(token)
    built_in = {
        "highway",
        "national",
        "provincial",
        "arterial",
        "county",
        "track",
        "river",
        "stream",
        "railway",
        "kv",
        "route",
        "road",
    }
    return frozenset(item for item in expanded if item in allowed or item not in built_in)


def resolved_line_styles(
    overrides: tuple[tuple[str, str, float], ...],
    cells: tuple[LegendCell, ...] | list[LegendCell] | None = None,
) -> dict[str, tuple[str, float]]:
    """
    合并默认线条样式和用户改过的颜色、线宽。

    旧图例表没有铁路格时，铁路仍用上下文里的灰色虚线。

    返回:
        ``key -> (颜色, 线宽)``。
    """
    styles = {key: (item.color, item.width) for key, item in default_line_styles(cells).items()}
    if "railway" not in styles:
        railway = category_spec(ContextCategory.RAILWAY)
        styles["railway"] = (railway.color, railway.width)
    for key, color, width in overrides:
        if width > 0:
            styles[str(key)] = (str(color), float(width))
    return styles


def marker_color(
    kind: str,
    cells: tuple[LegendCell, ...] | list[LegendCell] | None = None,
) -> str:
    """设施图标的颜色。和对应图例格相同。"""
    for cell in legend_cells_or_default(cells):
        if cell.role == "marker" and cell.kind == kind:
            return cell.color
    return "#333333"


def line_feature_id(
    key: str,
    label: str,
    first: tuple[float, float],
    last: tuple[float, float],
    point_count: int,
) -> str:
    """
    一条线路的稳定身份（经纬度，不跟预览图宽走）。

    删除后导出仍能按同一条线跳过。
    """
    return (
        f"L|{key}|{label}|{first[0]:.5f},{first[1]:.5f}|"
        f"{last[0]:.5f},{last[1]:.5f}|{point_count}"
    )


def place_feature_id(kind: str, name: str, lon: float, lat: float) -> str:
    """一个地名标记的稳定身份。"""
    return f"P|{kind}|{name}|{lon:.5f},{lat:.5f}"


def feature_style_key(folder: str, name: str) -> str:
    """
    项目线路用哪一种图例。

    只看当前文件夹名和对象名。工程总文件夹里的「500千伏」不能把下面的
    「路径」「塔基」都算成 110KV 以上线路，否则关掉那一格后只剩塔点、路径线消失。
    """
    leaf = folder.replace("\\", "/").split("/")[-1].strip()
    if _POWER_LINE.search(f"{leaf} {name}"):
        return "kv"
    return "route"


def category_line_key(category: ContextCategory) -> str | None:
    """
    一类周边线对应的图例键。

    点状地名返回 ``None``，它们走 :func:`place_mark_kind`。
    铁路返回 ``railway``，和图例里的铁路格对应。
    """
    if category is ContextCategory.RIVER:
        return "river"
    if category is ContextCategory.STREAM:
        return "stream"
    if category is ContextCategory.HIGHWAY:
        return "highway"
    if category is ContextCategory.NATIONAL:
        return "national"
    if category is ContextCategory.PROVINCIAL:
        return "provincial"
    if category is ContextCategory.ARTERIAL:
        return "national"
    if category is ContextCategory.COUNTY:
        return "county"
    if category is ContextCategory.ROAD:
        return "track"
    if category is ContextCategory.RAILWAY:
        return "railway"
    return None


def place_level(category: ContextCategory, place: str = "") -> str | None:
    """
    地名属于哪一级，供显隐勾选使用。

    返回 ``city`` / ``town`` / ``village``。认不出时返回 ``None``。
    """
    token = place.strip().lower()
    if token in _CITY_PLACES:
        return "city"
    if token == "town":
        return "town"
    if token in _VILLAGE_PLACES:
        return "village"
    if category is ContextCategory.TOWN:
        return "town"
    if category is ContextCategory.VILLAGE:
        return "village"
    return None


def place_visibility_choices() -> tuple[tuple[str, str], ...]:
    """地名分级勾选项。"""
    return (
        ("city", "市、县"),
        ("town", "主要乡镇"),
        ("village", "社区、村庄"),
    )


def default_visible_place_keys() -> tuple[str, ...]:
    """默认画出全部地名级别。施工图预置会再收窄。"""
    return tuple(key for key, _label in place_visibility_choices())


def construction_visible_line_keys() -> tuple[str, ...]:
    """施工平面图默认显示的线条：项目线路、高等级路、主干河流、铁路。"""
    return ("kv", "route", "highway", "national", "provincial", "river", "railway")


def construction_visible_place_keys() -> tuple[str, ...]:
    """施工平面图默认显示的地名：市、县和主要乡镇。"""
    return ("city", "town")


def normalize_visible_place_keys(
    keys: tuple[str, ...] | list[str] | None,
) -> frozenset[str]:
    """``None`` 表示全部地名都画。空列表表示一级都不画。"""
    allowed = {key for key, _label in place_visibility_choices()}
    if keys is None:
        return frozenset(allowed)
    if not keys:
        return frozenset()
    return frozenset(str(key) for key in keys if str(key) in allowed)


def place_mark_kind(category: ContextCategory, place: str = "") -> str | None:
    """
    地名用哪一个图例符号。

    ``city`` / ``county`` 是市、县，画五角星。
    ``town`` / ``village`` 等是乡镇、地名，画圆圈。
    没有留下原始 ``place`` 标签时，按类别回退：城镇用星，村庄用圆。
    """
    token = place.strip().lower()
    if token in _CITY_PLACES:
        return "star"
    if token in _TOWN_PLACES:
        return "ring"
    if category is ContextCategory.TOWN:
        return "star"
    if category is ContextCategory.VILLAGE:
        return "ring"
    return None


def lonlat_to_mercator(lon: float, lat: float) -> tuple[float, float]:
    """WGS84 经纬度 → Web 墨卡托米。和线路投影用的是同一套。"""
    x, y = mercantile.xy(lon, lat)
    return float(x), float(y)


@dataclass(frozen=True, slots=True)
class SheetView:
    """预览图像素和经纬度的换算。用户把图标放到图上时要能换回坐标。"""

    center_x: float
    center_y: float
    scale: float
    origin_x: float
    origin_y: float
    rotation: float = 0.0
    """与导出 ``map_rotation`` 相同的逆时针角。走廊放平后拖设施才能对上坐标。"""

    def pixel_to_mercator(self, x: float, y: float) -> tuple[float, float]:
        """图像素 → WGS84 墨卡托米。比例为 0 时返回图幅中心。"""
        if self.scale == 0:
            return self.center_x, self.center_y
        rx = (x - self.origin_x) / self.scale
        ry = -(y - self.origin_y) / self.scale
        cos_r = math.cos(self.rotation)
        sin_r = math.sin(self.rotation)
        mercator_x = self.center_x + cos_r * rx + sin_r * ry
        mercator_y = self.center_y - sin_r * rx + cos_r * ry
        return mercator_x, mercator_y

    def pixel_to_lonlat(self, x: float, y: float) -> tuple[float, float]:
        """图像素 → WGS84 经纬度。比例为 0 时返回 ``(0, 0)``。"""
        if self.scale == 0:
            return 0.0, 0.0
        mercator_x, mercator_y = self.pixel_to_mercator(x, y)
        lons, lats = mercator_to_lonlat(mercator_x, mercator_y)
        return float(lons[0]), float(lats[0])

    def lonlat_to_pixel(self, lon: float, lat: float) -> tuple[float, float]:
        """WGS84 经纬度 → 图像素。"""
        mercator_x, mercator_y = lonlat_to_mercator(lon, lat)
        dx = mercator_x - self.center_x
        dy = mercator_y - self.center_y
        cos_r = math.cos(self.rotation)
        sin_r = math.sin(self.rotation)
        rx = cos_r * dx - sin_r * dy
        ry = sin_r * dx + cos_r * dy
        return (
            self.origin_x + rx * self.scale,
            self.origin_y - ry * self.scale,
        )


@dataclass(frozen=True, slots=True)
class SheetPolyline:
    """一条已经投到图像素上的线。位置是事实，外观看 ``key``。"""

    key: str
    points: tuple[tuple[float, float], ...]
    label: str = ""
    label_at: tuple[float, float] | None = None
    hide_label: bool = False
    """重叠避让后收起这条线的名字。线本身还在。"""
    dashed: bool = False
    feature_id: str = ""
    """跨预览/导出尺寸仍稳定的身份，删除后用来跳过。"""

    source_id: str = ""
    """项目要素自己的 id。名称树按这个键关掉这一条的名字；周边线路为空。"""


@dataclass(frozen=True, slots=True)
class SheetPlace:
    """一个已经投到图像素上的地名。``kind`` 是 ``star`` 或 ``ring``。"""

    kind: str
    x: float
    y: float
    name: str
    feature_id: str = ""
    """跨预览/导出尺寸仍稳定的身份，删除后用来跳过。"""

    level: str = ""
    """``city`` / ``town`` / ``village``。名称树按这一级决定写不写名字。"""

    name_at: tuple[float, float] | None = None
    """名字左缘的图像素。空表示贴在符号右侧。"""

    hide_name: bool = False
    """重叠避让后收起这个名字。符号仍画在真实坐标上。"""


@dataclass(frozen=True, slots=True)
class SheetFacts:
    """
    这一张图上的事实。

    坐标是当前这张图像素，只给预览建可点击的对象用。
    保存时按原始数据重画，不拿这些像素去放大。
    """

    width: int
    height: int
    content: tuple[float, float, float, float]
    """线路区域 ``(left, top, width, height)``。"""

    view: SheetView
    lines: tuple[SheetPolyline, ...]
    places: tuple[SheetPlace, ...]


@dataclass(frozen=True, slots=True)
class TextStyle:
    """一段自由文字的外观。位置不在这里。"""

    family: str = "Microsoft YaHei"
    pixel_size: int = FREE_TEXT_PX
    bold: bool = False
    italic: bool = False
    color: str = "#1a1a1a"


@dataclass(frozen=True, slots=True)
class PlacedText:
    """用户添加的文字。位置是图幅比例，不跟地理走。"""

    text: str
    x: float
    y: float
    style: TextStyle = TextStyle()


@dataclass(frozen=True, slots=True)
class SheetEdits:
    """用户在预览上改过的东西。几何事实不在这里。"""

    line_styles: tuple[tuple[str, str, float], ...] = ()
    """``(key, 颜色, 线宽)``。线宽是 ``reference_width`` 这张图上的像素。"""

    markers: tuple[tuple[str, float, float], ...] = ()
    """``(符号名, 经度, 纬度)``。项目部、材料站、班组。"""

    texts: tuple[PlacedText, ...] = ()
    """用户添加的文字。"""

    icons: tuple[tuple[str, str], ...] = ()
    """非线条图例的自定义图标，``(符号名, 图片路径)``。空路径表示用内置图形。"""

    labels: tuple[tuple[str, str], ...] = ()
    """非线条图例的自定义名称，``(符号名, 显示名)``。"""

    line_label_pos: tuple[tuple[str, str, float, float], ...] = ()
    """用户拖过的线路名称，``(样式键, 文字, 经度, 纬度)``。没拖过的用默认左侧位置。"""

    legend_cells: tuple[tuple[str, str, str, str, str, float], ...] = ()
    """当前图例格子。空表示仍用内置模板。"""

    hidden_feature_ids: tuple[str, ...] = ()
    """用户在预览里删掉的线路/地名身份。导出时跳过。"""

    reference_width: int = 0
    """线宽和字号是按多宽的图量的。保存到更大的图上时要放大。"""

    def scaled(self, output_width: int) -> SheetEdits:
        """按输出图宽放大线宽和字号。经纬度、图标、名称和比例位置不变。"""
        if self.reference_width <= 0 or output_width <= 0 or output_width == self.reference_width:
            return self
        factor = output_width / self.reference_width
        return SheetEdits(
            line_styles=tuple((key, color, width * factor) for key, color, width in self.line_styles),
            markers=self.markers,
            texts=tuple(
                PlacedText(
                    item.text,
                    item.x,
                    item.y,
                    TextStyle(
                        item.style.family,
                        max(10, round(item.style.pixel_size * factor)),
                        item.style.bold,
                        item.style.italic,
                        item.style.color,
                    ),
                )
                for item in self.texts
            ),
            icons=self.icons,
            labels=self.labels,
            line_label_pos=self.line_label_pos,
            legend_cells=self.legend_cells,
            hidden_feature_ids=self.hidden_feature_ids,
            reference_width=output_width,
        )


def default_legend_label(
    kind: str,
    cells: tuple[LegendCell, ...] | list[LegendCell] | None = None,
) -> str:
    """非线条图例的内置名称。没有这种符号时返回空串。"""
    for cell in legend_cells_or_default(cells):
        if cell.kind == kind and cell.role in {"marker", "place", "north"}:
            return cell.label
    return ""
