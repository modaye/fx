"""记住框选导出预览页上的配置。

下次打开同一台机器上的预览，底图、尺寸、线条样式、自定义图标和文字样式
都按上次的来，不用重新设一遍。图上临时摆的设施和文字不在这里，它们跟这一张图走。
"""

from __future__ import annotations

import hashlib
import json
import shutil
from dataclasses import dataclass
from pathlib import Path

from PySide6.QtCore import Qt
from PySide6.QtGui import QImage

from fx.paths import get_app_data_dir
from fx.presentation.settings_values import settings_store as user_settings
from fx.features.map.presentation.drawing import ALLOWED_SUFFIXES
from fx.features.map.presentation.drawing import TextStyle

__all__ = [
    "MapExportPreviewPrefs",
    "copy_legend_icon",
    "load_map_export_preview_prefs",
    "save_map_export_preview_prefs",
]

_SETTINGS_KEY = "preferences/map_export_preview"
_ICON_DIR_NAME = "legend-icons"


@dataclass(frozen=True, slots=True)
class MapExportPreviewPrefs:
    """预览页要跨次记住的表单和样式。不含某一次框选里摆上的设施。"""

    width: int = 1600
    height: int = 1200
    basemap_key: str = ""
    """空串表示不铺底图。"""

    overlay_key: str = ""
    image_format: str = "png"
    include_context: bool = True
    show_labels: bool = True
    show_legend: bool = True
    note_heading: str = ""
    note_body: str = ""
    note_heading_px: int = 18
    note_body_px: int = 13
    sheet_inset: float = 28.0
    """说明框和图例共用的图边内边距。"""

    road_source: str = "osm"
    """高速、国道、省道来源。"""

    offline_data: str = ""
    allow_network: bool = True
    visible_line_keys: tuple[str, ...] = ()
    """要显示的线条种类。空列表表示一项都不画。旧配置缺这一项时，加载处回落默认。"""

    visible_place_keys: tuple[str, ...] = ()
    """要显示的地名级别。空列表表示一级都不画。旧配置缺这一项时，加载处回落默认。"""

    hidden_name_keys: tuple[str, ...] = ()
    """关掉的名称键。空表示名称都显示。旧配置没有这一项时，再看 ``show_labels``。"""

    name_visibility_rev: int = 0
    """名称默认规则的版本。``0`` 表示还没套过施工图默认关塔号和村庄名。"""

    show_annotation_lengths: bool = True
    """是否画出手绘折线旁边的里程。"""

    north_arrow_pos: tuple[float, float] | None = None
    """上次拖过的指北针中心比例。没拖过为空。"""

    preview_view: tuple[float, float, float] | None = None
    """上次预览的缩放与偏移 ``(比例, 原点x, 原点y)``，按图幅尺寸比例存。没调过为空。"""

    line_styles: tuple[tuple[str, str, float], ...] = ()
    """``(key, 颜色, 线宽)``。线宽按 ``reference_width`` 那张预览图。"""

    legend_icons: tuple[tuple[str, str], ...] = ()
    """``(符号名, 图片路径)``。"""

    legend_sizes: tuple[tuple[str, int], ...] = ()
    """``(符号名, 图上边长像素)``。"""

    legend_labels: tuple[tuple[str, str], ...] = ()
    """``(符号名, 显示名)``。"""

    legend_cells: tuple[tuple[str, str, str, str, str, float], ...] = ()
    """自定义图例表。空表示仍用内置模板。"""

    text_style: TextStyle = TextStyle()
    reference_width: int = 0


def load_map_export_preview_prefs() -> MapExportPreviewPrefs | None:
    """读上次的预览配置。还没存过，或内容损坏时返回 ``None``。"""
    raw = user_settings().value(_SETTINGS_KEY, "")
    if not raw:
        return None
    try:
        payload = json.loads(str(raw))
    except ValueError:
        return None
    if not isinstance(payload, dict):
        return None
    return _from_payload(payload)


def save_map_export_preview_prefs(prefs: MapExportPreviewPrefs) -> None:
    """写回预览配置。失败时静默跳过，不打断正在导出的操作。"""
    user_settings().setValue(_SETTINGS_KEY, json.dumps(_to_payload(prefs), ensure_ascii=False))


def copy_legend_icon(source: Path) -> str:
    """
    把用户选的图标复制到应用数据目录。

    不直接引用原路径：原文件以后被移动或删除，图例就空了。
    同一张图重复选择会复用已有副本。

    返回:
        副本的绝对路径。

    异常:
        ValueError: 格式不支持，或图片读不出来。
    """
    suffix = source.suffix.lower()
    if suffix not in ALLOWED_SUFFIXES:
        allowed = "、".join(sorted(ALLOWED_SUFFIXES))
        raise ValueError(f"不支持的图片格式 {suffix}。可用：{allowed}")
    raw = source.read_bytes()
    if not raw:
        raise ValueError("图片文件是空的。")
    image = QImage()
    if not image.loadFromData(raw):
        raise ValueError("这张图片无法解析，可能已损坏。")
    digest = hashlib.sha1(raw).hexdigest()[:12]
    folder = get_app_data_dir() / _ICON_DIR_NAME
    folder.mkdir(parents=True, exist_ok=True)
    target = folder / f"{digest}{suffix}"
    if not target.is_file():
        if max(image.width(), image.height()) <= 256:
            shutil.copyfile(source, target)
        else:
            fitted = image.scaled(
                256,
                256,
                Qt.AspectRatioMode.KeepAspectRatio,
                Qt.TransformationMode.SmoothTransformation,
            )
            fitted.save(str(target))
    return str(target)


def _from_payload(payload: dict[str, object]) -> MapExportPreviewPrefs:
    """把存盘的字典收成配置。缺字段时用默认值，多出来的字段忽略。"""
    style = payload.get("text_style")
    style_map = style if isinstance(style, dict) else {}
    return MapExportPreviewPrefs(
        width=_int(payload.get("width"), 1600),
        height=_int(payload.get("height"), 1200),
        basemap_key=str(payload.get("basemap_key", "")),
        overlay_key=str(payload.get("overlay_key", "")),
        image_format=str(payload.get("image_format", "png")),
        include_context=bool(payload.get("include_context", True)),
        show_labels=bool(payload.get("show_labels", True)),
        show_legend=bool(payload.get("show_legend", True)),
        note_heading=str(payload.get("note_heading", "")),
        note_body=str(payload.get("note_body", "")),
        note_heading_px=_int(payload.get("note_heading_px"), 18),
        note_body_px=_int(payload.get("note_body_px"), 13),
        sheet_inset=float(payload.get("sheet_inset", 28) or 28),
        road_source=str(payload.get("road_source", "osm") or "osm"),
        offline_data=str(payload.get("offline_data", "")),
        allow_network=bool(payload.get("allow_network", True)),
        visible_line_keys=_string_list(payload.get("visible_line_keys")),
        visible_place_keys=_string_list(payload.get("visible_place_keys")),
        hidden_name_keys=_string_list(payload.get("hidden_name_keys")),
        name_visibility_rev=_int(payload.get("name_visibility_rev"), 0),
        show_annotation_lengths=bool(payload.get("show_annotation_lengths", True)),
        north_arrow_pos=_pair(payload.get("north_arrow_pos")),
        preview_view=_triple(payload.get("preview_view")),
        line_styles=_pairs(payload.get("line_styles")),
        legend_icons=_text_pairs(payload.get("legend_icons")),
        legend_sizes=_size_pairs(payload.get("legend_sizes")),
        legend_labels=_text_pairs(payload.get("legend_labels")),
        legend_cells=_legend_cell_rows(payload.get("legend_cells")),
        text_style=TextStyle(
            family=str(style_map.get("family", "Microsoft YaHei")),
            pixel_size=_int(style_map.get("pixel_size"), 16),
            bold=bool(style_map.get("bold", False)),
            italic=bool(style_map.get("italic", False)),
            color=str(style_map.get("color", "#1a1a1a")),
        ),
        reference_width=_int(payload.get("reference_width"), 0),
    )


def _to_payload(prefs: MapExportPreviewPrefs) -> dict[str, object]:
    """配置 → 可放进 QSettings 的 JSON 对象。"""
    return {
        "width": prefs.width,
        "height": prefs.height,
        "basemap_key": prefs.basemap_key,
        "overlay_key": prefs.overlay_key,
        "image_format": prefs.image_format,
        "include_context": prefs.include_context,
        "show_labels": prefs.show_labels,
        "show_legend": prefs.show_legend,
        "note_heading": prefs.note_heading,
        "note_body": prefs.note_body,
        "note_heading_px": prefs.note_heading_px,
        "note_body_px": prefs.note_body_px,
        "sheet_inset": prefs.sheet_inset,
        "road_source": prefs.road_source,
        "offline_data": prefs.offline_data,
        "allow_network": prefs.allow_network,
        "visible_line_keys": list(prefs.visible_line_keys),
        "visible_place_keys": list(prefs.visible_place_keys),
        "hidden_name_keys": list(prefs.hidden_name_keys),
        "name_visibility_rev": prefs.name_visibility_rev,
        "show_annotation_lengths": prefs.show_annotation_lengths,
        "north_arrow_pos": list(prefs.north_arrow_pos) if prefs.north_arrow_pos else None,
        "preview_view": list(prefs.preview_view) if prefs.preview_view else None,
        "line_styles": [list(item) for item in prefs.line_styles],
        "legend_icons": [list(item) for item in prefs.legend_icons],
        "legend_sizes": [list(item) for item in prefs.legend_sizes],
        "legend_labels": [list(item) for item in prefs.legend_labels],
        "legend_cells": [list(item) for item in prefs.legend_cells],
        "text_style": {
            "family": prefs.text_style.family,
            "pixel_size": prefs.text_style.pixel_size,
            "bold": prefs.text_style.bold,
            "italic": prefs.text_style.italic,
            "color": prefs.text_style.color,
        },
        "reference_width": prefs.reference_width,
    }


def _pairs(value: object) -> tuple[tuple[str, str, float], ...]:
    """线条样式列表。坏行直接丢掉。"""
    if not isinstance(value, list):
        return ()
    rows: list[tuple[str, str, float]] = []
    for item in value:
        if not isinstance(item, list) or len(item) != 3:
            continue
        try:
            width = float(item[2])
        except (TypeError, ValueError):
            continue
        if width <= 0:
            continue
        rows.append((str(item[0]), str(item[1]), width))
    return tuple(rows)


def _size_pairs(value: object) -> tuple[tuple[str, int], ...]:
    """图标边长列表。坏行直接丢掉。"""
    if not isinstance(value, list):
        return ()
    rows: list[tuple[str, int]] = []
    for item in value:
        if not isinstance(item, list) or len(item) != 2:
            continue
        try:
            size = int(item[1])
        except (TypeError, ValueError):
            continue
        if size <= 0:
            continue
        rows.append((str(item[0]), size))
    return tuple(rows)


def _text_pairs(value: object) -> tuple[tuple[str, str], ...]:
    """图标路径列表。坏行直接丢掉。"""
    if not isinstance(value, list):
        return ()
    rows: list[tuple[str, str]] = []
    for item in value:
        if not isinstance(item, list) or len(item) != 2:
            continue
        kind = str(item[0]).strip()
        path = str(item[1]).strip()
        if kind and path:
            rows.append((kind, path))
    return tuple(rows)


def _string_list(value: object) -> tuple[str, ...]:
    """字符串列表。坏项丢掉。"""
    if not isinstance(value, list):
        return ()
    return tuple(str(item).strip() for item in value if str(item).strip())


def _legend_cell_rows(value: object) -> tuple[tuple[str, str, str, str, str, float], ...]:
    """图例表存盘格式。坏行丢掉。"""
    if not isinstance(value, list):
        return ()
    rows: list[tuple[str, str, str, str, str, float]] = []
    for item in value:
        if not isinstance(item, list) or len(item) != 6:
            continue
        try:
            width = float(item[5])
        except (TypeError, ValueError):
            continue
        kind = str(item[0]).strip()
        role = str(item[2]).strip()
        if not kind or role not in {"marker", "place", "line", "north"}:
            continue
        if role == "marker":
            from fx.features.map.presentation.drawing import canonical_marker_kind

            kind = canonical_marker_kind(kind)
        rows.append((kind, str(item[1]), role, str(item[3]), str(item[4]), width))
    return tuple(rows)


def _pair(value: object) -> tuple[float, float] | None:
    """两个浮点数。格式不对时当作没存过。"""
    if not isinstance(value, (list, tuple)) or len(value) != 2:
        return None
    try:
        return float(value[0]), float(value[1])
    except (TypeError, ValueError):
        return None


def _triple(value: object) -> tuple[float, float, float] | None:
    """三个浮点数，供预览视图使用。格式不对时当作没存过。"""
    if not isinstance(value, (list, tuple)) or len(value) != 3:
        return None
    try:
        return float(value[0]), float(value[1]), float(value[2])
    except (TypeError, ValueError):
        return None


def _int(value: object, fallback: int) -> int:
    """把存盘的数字收回来。不是整数时用默认值。"""
    try:
        return int(value)  # type: ignore[arg-type]
    except (TypeError, ValueError):
        return fallback
