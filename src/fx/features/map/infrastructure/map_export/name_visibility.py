"""名称显隐。对象还在不在，由图例的线路/地名勾选决定；这里只决定名字画不画。

地图画布、出图预览和成品渲染都读同一份隐藏键。父级关掉时，叶子即使单独勾过也不画。
"""

from __future__ import annotations

from collections.abc import Collection, Iterable, Sequence

from fx.features.map.infrastructure.map_export.sheet_edit import line_visibility_choices, place_visibility_choices
from fx.features.map.infrastructure.ovital.model import GeometryKind, MapFeature

__all__ = [
    "KEY_LINE_NAMES",
    "KEY_MASTER",
    "KEY_DRAWN_LINES",
    "KEY_PINS",
    "KEY_PLACE_NAMES",
    "KEY_PROJECT",
    "KEY_PROJECT_LINES",
    "KEY_TOWERS",
    "NameVisibility",
    "construction_hidden_name_keys",
    "feature_name_keys",
    "folder_key",
    "folder_prefixes",
    "is_point_only",
    "line_name_choices",
    "line_name_key",
    "migrated_hidden_name_keys",
    "drawn_line_key",
    "pin_key",
    "place_name_key",
    "project_feature_key",
]

KEY_MASTER = "names"
"""总开关。关掉后所有名称都不画。"""

KEY_PROJECT = "project"
"""项目对象名称，含塔号和项目线路名。"""

KEY_TOWERS = "towers"
"""塔位、点状对象的名称。"""

KEY_PROJECT_LINES = "project-lines"
"""项目线路名称。"""

KEY_PINS = "pins"
"""设施图钉名称。具体某一枚仍看图钉自己的 ``show_label``。"""

KEY_DRAWN_LINES = "drawn-lines"
"""用户手绘的直线、折线和曲线。"""

KEY_LINE_NAMES = "line-names"
"""周边公路、河流、铁路的名称。"""

KEY_PLACE_NAMES = "place-names"
"""市县、乡镇、村庄的名称。地名符号是否画出仍看地名级别勾选。"""


def folder_key(path: str) -> str:
    """文件夹路径对应的名称键。路径用 ``父级 / 子级``。"""
    return f"folder:{path}"


def project_feature_key(feature_id: str) -> str:
    """单个项目对象的名称键。"""
    return f"feature:{feature_id}"


def pin_key(pin_id: str) -> str:
    """单个设施图钉的名称键。"""
    return f"pin:{pin_id}"


def drawn_line_key(line_id: str) -> str:
    """一条手绘线的图层键。"""
    return f"drawn-line:{line_id}"


def line_name_key(style_key: str) -> str:
    """一类线路名称的键。``kv`` / ``route`` 是项目线路，其余是周边线路。"""
    return f"line-name:{style_key}"


def place_name_key(level: str) -> str:
    """一级地名名称的键：``city`` / ``town`` / ``village``。"""
    return f"place-name:{level}"


def folder_prefixes(folder: str) -> tuple[str, ...]:
    """把 ``工程 / 分组`` 拆成从根到叶的路径前缀。"""
    if not folder:
        return ()
    built = ""
    prefixes: list[str] = []
    for part in folder.split(" / "):
        built = part if not built else f"{built} / {part}"
        prefixes.append(built)
    return tuple(prefixes)


def is_point_only(feature: MapFeature) -> bool:
    """只有点、没有线或面的对象，按塔号一类处理。"""
    kinds = {part.kind for part in feature.parts}
    return kinds == {GeometryKind.POINT}


def feature_name_keys(feature: MapFeature) -> tuple[str, ...]:
    """画出这个对象名称时，需要全部打开的键。"""
    keys = [KEY_MASTER, KEY_PROJECT]
    keys.extend(folder_key(path) for path in folder_prefixes(feature.folder))
    keys.append(project_feature_key(feature.id))
    keys.append(KEY_TOWERS if is_point_only(feature) else KEY_PROJECT_LINES)
    return tuple(keys)


def line_name_choices() -> tuple[tuple[str, str], ...]:
    """图层表里可单独开关的线路名。项目线路和周边线路都在这里。"""
    return line_visibility_choices()


def construction_hidden_name_keys() -> tuple[str, ...]:
    """施工平面图默认关掉的名称：塔号、村庄名、设施名和乡村路名。"""
    return (KEY_TOWERS, place_name_key("village"), KEY_PINS, line_name_key("track"))


def migrated_hidden_name_keys(
    hidden: Sequence[str] | None,
    *,
    show_labels: bool,
) -> tuple[str, ...]:
    """
    读旧偏好。

    已经存过隐藏键时原样使用。旧配置只有「显示线路名称」关掉时，
    把各类线路名收进隐藏键，地名仍按原来的规则保留。
    """
    if hidden:
        return tuple(sorted({str(key).strip() for key in hidden if str(key).strip()}))
    if show_labels:
        return ()
    keys = [KEY_LINE_NAMES, KEY_PROJECT_LINES, line_name_key("kv"), line_name_key("route")]
    keys.extend(line_name_key(style_key) for style_key, _label in line_name_choices())
    return tuple(sorted(set(keys)))


class NameVisibility:
    """一份隐藏键。查询时父级关掉，子级名称也不画。"""

    def __init__(self, hidden: Collection[str] | None = None) -> None:
        self._hidden = frozenset(str(key) for key in (hidden or ()) if str(key))

    @property
    def hidden(self) -> frozenset[str]:
        """当前关掉的键。"""
        return self._hidden

    def keys(self) -> tuple[str, ...]:
        """便于写入会话和偏好的有序隐藏键。"""
        return tuple(sorted(self._hidden))

    def visible(self, *keys: str) -> bool:
        """这些键以及总开关都打开时，名称才画出来。"""
        if KEY_MASTER in self._hidden:
            return False
        return not any(key in self._hidden for key in keys if key)

    def feature_name_visible(self, feature: MapFeature) -> bool:
        """项目对象的名称是否画出。"""
        return self.visible(*feature_name_keys(feature))

    def item_name_visible(
        self,
        *,
        feature_id: str,
        folder: str,
        point_only: bool,
    ) -> bool:
        """画布上的对象条目是否写名称。"""
        keys = [KEY_PROJECT, project_feature_key(feature_id)]
        keys.extend(folder_key(path) for path in folder_prefixes(folder))
        keys.append(KEY_TOWERS if point_only else KEY_PROJECT_LINES)
        return self.visible(*keys)

    def line_name_visible(self, style_key: str, *, feature_id: str = "", folder: str = "") -> bool:
        """一类线路的名称是否画出。项目线路还可以按单个对象关掉。"""
        if style_key in {"kv", "route"}:
            keys = [KEY_PROJECT, KEY_PROJECT_LINES, line_name_key(style_key)]
            if folder:
                keys.extend(folder_key(path) for path in folder_prefixes(folder))
            if feature_id:
                keys.append(project_feature_key(feature_id))
            return self.visible(*keys)
        return self.visible(KEY_LINE_NAMES, line_name_key(style_key))

    def place_name_visible(self, level: str) -> bool:
        """一级地名的名称是否画出。级别为空时，只看地名名称总开关。"""
        if level:
            return self.visible(KEY_PLACE_NAMES, place_name_key(level))
        return self.visible(KEY_PLACE_NAMES)

    def pin_name_visible(self, pin_id: str, *, show_label: bool) -> bool:
        """设施名称是否画出。图钉自己关掉名称时，这里也关掉。"""
        if not show_label:
            return False
        keys = [KEY_PINS]
        if pin_id:
            keys.append(pin_key(pin_id))
        return self.visible(*keys)

    def any_line_name_visible(self) -> bool:
        """还有没有线路名开着。给旧的「显示线路名称」字段用。"""
        return any(self.line_name_visible(style_key) for style_key, _label in line_name_choices())

    def conceal(self, key: str) -> NameVisibility:
        """关掉一个键。"""
        if not key or key in self._hidden:
            return self
        return NameVisibility(self._hidden | {key})

    def reveal(self, keys: Iterable[str]) -> NameVisibility:
        """打开这些键。点开子级时，祖先也要一起打开，否则叶子仍被父级挡住。"""
        opened = {str(key) for key in keys if str(key)}
        if not opened or opened.isdisjoint(self._hidden):
            return self
        return NameVisibility(self._hidden - opened)

    def replace_hidden(self, hidden: Collection[str]) -> NameVisibility:
        """换成另一组隐藏键。"""
        return NameVisibility(hidden)
