"""一份地图在浏览页和出图页之间共用的会话。

标注仍由地图页签持有。这里管图例表、对象显隐、名称显隐和当前出图范围。
两页的图层表和名称树都绑这一份，避免各改各的。
"""

from __future__ import annotations

from PySide6.QtCore import QObject, Signal

from fx.features.map.infrastructure.map_export.name_visibility import (
    KEY_LINE_NAMES,
    KEY_MASTER,
    KEY_PLACE_NAMES,
    KEY_PROJECT,
    KEY_PROJECT_LINES,
    NameVisibility,
    construction_hidden_name_keys,
    line_name_key,
    migrated_hidden_name_keys,
    place_name_key,
)
from fx.features.map.infrastructure.map_export.sheet_edit import (
    LEGEND_CELLS,
    LegendCell,
    canonical_marker_kind,
    clone_legend_cells,
    construction_visible_line_keys,
    normalize_visible_line_keys,
    construction_visible_place_keys,
    decode_legend_cells,
    default_legend_label,
    encode_legend_cells,
    legend_cells_or_default,
    line_visibility_choices,
)
from fx.ui.map_export_prefs import (
    MapExportPreviewPrefs,
    load_map_export_preview_prefs,
    save_map_export_preview_prefs,
)

__all__ = ["MapSheetSession", "drop_session", "persist_session_sheet", "session_for"]

_SESSIONS: dict[str, MapSheetSession] = {}


class MapSheetSession(QObject):
    """一张地图的图例与出图范围。地图页创建，出图页复用。"""

    legend_changed = Signal()
    """图例格子、名称、图标或线条样式变了。"""

    visibility_changed = Signal()
    """线路、地名或指北针的显隐变了。"""

    name_visibility_changed = Signal()
    """名称显隐变了。对象还在，只是名字画或不画。"""

    lengths_changed = Signal()
    """手绘线长度标注的总开关变了。"""

    def __init__(
        self,
        node_id: str,
        parent: QObject | None = None,
        *,
        load_prefs: bool = True,
    ) -> None:
        super().__init__(parent)
        self.node_id = node_id
        self.legend_cells: list[LegendCell] = clone_legend_cells()
        self.labels: dict[str, str] = {}
        self.icons: dict[str, str] = {}
        self.sizes: dict[str, int] = {}
        self.line_styles: dict[str, tuple[str, float]] = {}
        self.visible_line_keys: tuple[str, ...] = construction_visible_line_keys()
        self.visible_place_keys: tuple[str, ...] = construction_visible_place_keys()
        self.hidden_name_keys: tuple[str, ...] = construction_hidden_name_keys()
        """关掉的名称键。施工图默认不写塔号和村庄名。"""
        self.viewport: tuple[float, float, float, float] | None = None
        """框选范围的外接盒。``None`` 表示整图外扩。"""
        self.viewport_quad: tuple[tuple[float, float], ...] | None = None
        """框选屏幕矩形的四个世界坐标角。走廊放平时按这四个角裁。"""
        self.show_annotation_lengths: bool = True
        """是否画出手绘折线的长度文字。"""
        if load_prefs:
            self._apply_saved_prefs()

    def cells(self) -> tuple[LegendCell, ...]:
        """当前图例表。"""
        return tuple(self.legend_cells)

    def encoded_cells(self) -> tuple[tuple[str, str, str, str, str, float], ...]:
        """写入偏好或导出选项的图例表。仍是内置模板时返回空。"""
        if self.legend_cells == list(LEGEND_CELLS):
            return ()
        return encode_legend_cells(self.legend_cells)

    def replace_cells(self, cells: tuple[LegendCell, ...] | list[LegendCell]) -> None:
        """整表替换图例。新出现的线条默认画出，删掉的线条从显隐里拿掉。"""
        cloned = clone_legend_cells(legend_cells_or_default(cells))
        if cloned == self.legend_cells:
            return
        old_keys = {
            cell.style_key for cell in self.legend_cells if cell.role == "line" and cell.style_key
        }
        new_keys = {cell.style_key for cell in cloned if cell.role == "line" and cell.style_key}
        self.legend_cells = cloned
        kept = [key for key in self.visible_line_keys if key in new_keys]
        for key in sorted(new_keys - old_keys):
            if key not in kept:
                kept.append(key)
        visibility_changed = tuple(kept) != self.visible_line_keys
        if visibility_changed:
            self.visible_line_keys = tuple(kept)
        self.legend_changed.emit()
        if visibility_changed:
            self.visibility_changed.emit()

    def set_label(self, kind: str, label: str) -> None:
        """改一格的显示名。与默认名相同时不再单独记。"""
        key = canonical_marker_kind(kind)
        text = label.strip()
        default = (
            default_legend_label(key, LEGEND_CELLS)
            or default_legend_label(key, self.legend_cells)
            or key
        )
        if not text or text == default:
            if key not in self.labels:
                return
            self.labels.pop(key, None)
        elif self.labels.get(key) == text:
            return
        else:
            self.labels[key] = text
        updated: list[LegendCell] = []
        for cell in self.legend_cells:
            if cell.kind == key and cell.role in {"marker", "place", "north"} and cell.label != (text or default):
                updated.append(
                    LegendCell(cell.kind, text or default, cell.role, cell.style_key, cell.color, cell.width)
                )
            else:
                updated.append(cell)
        self.legend_cells = updated
        self.legend_changed.emit()

    def set_icon(self, kind: str, path: str) -> None:
        """改一格的自定义图标。空路径恢复内置图形。"""
        key = canonical_marker_kind(kind)
        if path:
            if self.icons.get(key) == path:
                return
            self.icons[key] = path
        elif key in self.icons:
            self.icons.pop(key, None)
        else:
            return
        self.legend_changed.emit()

    def set_size(self, kind: str, size_px: int) -> None:
        """改一格图标在图上的边长，单位像素。"""
        key = canonical_marker_kind(kind)
        size = max(12, min(64, int(size_px)))
        if self.sizes.get(key) == size:
            return
        self.sizes[key] = size
        self.legend_changed.emit()

    def set_line_style(self, style_key: str, color: str, width: float) -> None:
        """改一种线条的颜色和线宽。"""
        if not style_key or width <= 0:
            return
        current = self.line_styles.get(style_key)
        if current == (color, width):
            return
        self.line_styles[style_key] = (color, width)
        self.legend_changed.emit()

    def replace_line_styles(self, styles: dict[str, tuple[str, float]]) -> None:
        """整表替换改过的线型。没改过的种类不进这张表，地图仍用文件样式。"""
        normalized = {
            str(key): (str(color), float(width))
            for key, (color, width) in styles.items()
            if key and width > 0
        }
        if normalized == self.line_styles:
            return
        self.line_styles = normalized
        self.legend_changed.emit()

    def set_visible_line_keys(self, keys: tuple[str, ...] | list[str]) -> None:
        """记下要画的线条种类。"""
        allowed = [key for key, _label in line_visibility_choices(self.legend_cells)]
        visible = normalize_visible_line_keys(keys, self.legend_cells)
        normalized = tuple(key for key in allowed if key in visible)
        extra = tuple(key for key in visible if key not in allowed)
        normalized = normalized + extra
        if normalized == self.visible_line_keys:
            return
        self.visible_line_keys = normalized
        self.visibility_changed.emit()

    def set_visible_place_keys(self, keys: tuple[str, ...] | list[str]) -> None:
        """记下要画的地名级别。"""
        normalized = tuple(keys)
        if normalized == self.visible_place_keys:
            return
        self.visible_place_keys = normalized
        self.visibility_changed.emit()

    def set_north_visible(self, visible: bool) -> None:
        """从图例里加上或拿掉指北针。"""
        has_north = any(cell.role == "north" for cell in self.legend_cells)
        if visible == has_north:
            return
        if visible:
            north = next((cell for cell in LEGEND_CELLS if cell.role == "north"), None)
            if north is None:
                return
            self.legend_cells = [north, *self.legend_cells]
        else:
            self.legend_cells = [cell for cell in self.legend_cells if cell.role != "north"]
        self.legend_changed.emit()
        self.visibility_changed.emit()

    def north_visible(self) -> bool:
        """图例是否包含指北针。"""
        return any(cell.role == "north" for cell in self.legend_cells)

    def apply_construction_preset(self) -> None:
        """套用施工平面图的默认显隐。"""
        self.visible_line_keys = construction_visible_line_keys()
        self.visible_place_keys = construction_visible_place_keys()
        self.hidden_name_keys = construction_hidden_name_keys()
        self.visibility_changed.emit()
        self.name_visibility_changed.emit()

    def toggle_line(self, style_key: str, visible: bool) -> None:
        """勾选或取消一种线条。"""
        current = list(self.visible_line_keys)
        if visible and style_key not in current:
            current.append(style_key)
        if not visible and style_key in current:
            current = [key for key in current if key != style_key]
        self.set_visible_line_keys(tuple(current))

    def name_visibility(self) -> NameVisibility:
        """当前名称显隐。画布、预览和渲染都读这一份。"""
        return NameVisibility(self.hidden_name_keys)

    def set_show_annotation_lengths(self, visible: bool) -> None:
        """总开关手绘线旁边的里程。"""
        visible = bool(visible)
        if self.show_annotation_lengths == visible:
            return
        self.show_annotation_lengths = visible
        self.lengths_changed.emit()

    def set_hidden_name_keys(self, keys: tuple[str, ...] | list[str]) -> None:
        """记下关掉的名称键。"""
        normalized = tuple(sorted({str(key).strip() for key in keys if str(key).strip()}))
        if normalized == self.hidden_name_keys:
            return
        self.hidden_name_keys = normalized
        self.name_visibility_changed.emit()

    def toggle_place(self, place_key: str, visible: bool) -> None:
        """勾选或取消一个地名级别。"""
        current = list(self.visible_place_keys)
        if visible and place_key not in current:
            current.append(place_key)
        if not visible and place_key in current:
            current = [key for key in current if key != place_key]
        self.set_visible_place_keys(tuple(current))

    def set_line_name_visible(self, style_key: str, visible: bool) -> None:
        """打开或关掉一类线路的名称。打开时把挡住它的上级一并打开。"""
        if not style_key:
            return
        visibility = self.name_visibility()
        key = line_name_key(style_key)
        if visible:
            ancestors = [KEY_MASTER, key]
            if style_key in {"kv", "route"}:
                ancestors.extend((KEY_PROJECT, KEY_PROJECT_LINES))
            else:
                ancestors.append(KEY_LINE_NAMES)
            visibility = visibility.reveal(ancestors)
        else:
            visibility = visibility.conceal(key)
        self.set_hidden_name_keys(visibility.keys())

    def set_place_name_visible(self, level: str, visible: bool) -> None:
        """打开或关掉一级地名的名称。打开时把地名名称总开关一并打开。"""
        if not level:
            return
        visibility = self.name_visibility()
        key = place_name_key(level)
        if visible:
            visibility = visibility.reveal((KEY_MASTER, KEY_PLACE_NAMES, key))
        else:
            visibility = visibility.conceal(key)
        self.set_hidden_name_keys(visibility.keys())

    def display_label(self, cell: LegendCell) -> str:
        """格子上实际显示的名称。"""
        if cell.role in {"marker", "place", "north"}:
            return self.labels.get(cell.kind, cell.label)
        return cell.label

    def _apply_saved_prefs(self) -> None:
        """打开地图时沿用上次出图记住的图例和显隐。"""
        prefs = load_map_export_preview_prefs()
        if prefs is None:
            return
        decoded = decode_legend_cells(prefs.legend_cells)
        if decoded:
            self.legend_cells = clone_legend_cells(decoded)
        self.labels = {
            canonical_marker_kind(kind): label.strip()
            for kind, label in prefs.legend_labels
            if kind and label.strip()
        }
        self.icons = {
            canonical_marker_kind(kind): path for kind, path in prefs.legend_icons if kind and path
        }
        self.sizes = {
            canonical_marker_kind(kind): int(size)
            for kind, size in prefs.legend_sizes
            if kind and int(size) > 0
        }
        self.line_styles = {
            key: (color, width) for key, color, width in prefs.line_styles if key and width > 0
        }
        if prefs.visible_line_keys:
            visible = normalize_visible_line_keys(prefs.visible_line_keys, self.legend_cells)
            ordered = tuple(
                key for key, _label in line_visibility_choices(self.legend_cells) if key in visible
            )
            extra = tuple(key for key in visible if key not in ordered)
            self.visible_line_keys = ordered + extra
        if prefs.visible_place_keys:
            self.visible_place_keys = tuple(prefs.visible_place_keys)
        self.hidden_name_keys = _prefs_hidden_name_keys(prefs)
        self.show_annotation_lengths = bool(prefs.show_annotation_lengths)

    def snapshot_prefs_fields(self) -> tuple[
        tuple[str, ...],
        tuple[str, ...],
        tuple[tuple[str, str, float], ...],
        tuple[tuple[str, str], ...],
        tuple[tuple[str, str], ...],
        tuple[tuple[str, str, str, str, str, float], ...],
    ]:
        """给偏好落盘用的图例字段。"""
        styles = tuple((key, color, width) for key, (color, width) in self.line_styles.items())
        return (
            self.visible_line_keys,
            self.visible_place_keys,
            styles,
            tuple(self.icons.items()),
            tuple(self.labels.items()),
            self.encoded_cells(),
        )


def session_for(node_id: str) -> MapSheetSession:
    """取出这份地图的会话。还没有就建一份。"""
    session = _SESSIONS.get(node_id)
    if session is None:
        session = MapSheetSession(node_id)
        _SESSIONS[node_id] = session
    return session


def drop_session(node_id: str) -> None:
    """地图页关闭后丢掉会话，避免下次打开还带着上一次的框选范围。"""
    session = _SESSIONS.pop(node_id, None)
    if session is not None:
        session.deleteLater()


def persist_session_sheet(session: MapSheetSession) -> None:
    """把会话里的图例、对象显隐和名称显隐记进预览偏好。表单上的尺寸和底图保持原样。"""
    from dataclasses import replace

    current = load_map_export_preview_prefs() or MapExportPreviewPrefs()
    lines, places, styles, icons, labels, cells = session.snapshot_prefs_fields()
    save_map_export_preview_prefs(
        replace(
            current,
            visible_line_keys=lines,
            visible_place_keys=places,
            line_styles=styles,
            legend_icons=icons,
            legend_sizes=tuple(session.sizes.items()),
            legend_labels=labels,
            legend_cells=cells,
            hidden_name_keys=session.hidden_name_keys,
            show_labels=session.name_visibility().any_line_name_visible(),
            name_visibility_rev=2,
            show_annotation_lengths=session.show_annotation_lengths,
        )
    )


def apply_prefs_visibility(session: MapSheetSession, prefs: MapExportPreviewPrefs | None) -> None:
    """把偏好里的显隐写进会话。测试可直接传入。"""
    if prefs is None:
        return
    if prefs.visible_line_keys:
        session.visible_line_keys = tuple(prefs.visible_line_keys)
    if prefs.visible_place_keys:
        session.visible_place_keys = tuple(prefs.visible_place_keys)
    session.hidden_name_keys = _prefs_hidden_name_keys(prefs)
    session.show_annotation_lengths = bool(prefs.show_annotation_lengths)


def _prefs_hidden_name_keys(prefs: MapExportPreviewPrefs) -> tuple[str, ...]:
    """
    读偏好里的名称隐藏键。

    旧配置没写过版本号、隐藏键又是空的，按施工图默认关掉塔号和村庄名。
    版本号小于 2 时，再补上设施名和乡村路名。用户按新版本保存后，以当时的勾选为准。
    """
    if prefs.name_visibility_rev < 1 and not prefs.hidden_name_keys and prefs.show_labels:
        return construction_hidden_name_keys()
    hidden = migrated_hidden_name_keys(
        prefs.hidden_name_keys,
        show_labels=prefs.show_labels,
    )
    if prefs.name_visibility_rev < 2:
        extra = construction_hidden_name_keys()
        return tuple(sorted(set(hidden) | set(extra)))
    return hidden
