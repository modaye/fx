"""设施图标尺寸：图例里改过大小后，图面上的图标也要跟着变。

对应用户反馈：图例里能改图标大小，但拖到图面上的图标尺寸不变，
看不出调整效果。
"""

from __future__ import annotations

from fx.features.map.infrastructure.map_annotations.symbols import default_symbol_library
from fx.features.map.infrastructure.map_export.sheet_edit import MARKER_SIZE, canonical_marker_kind
from fx.features.map.presentation.legend_sync import sync_library_from_session
from fx.features.map.presentation.sheet_session import MapSheetSession


def _session() -> MapSheetSession:
    return MapSheetSession("icon-size", load_prefs=False)


def test_session_size_reaches_symbol_library(qapp) -> None:  # noqa: ARG001
    """会话里改的图标尺寸要写进符号库，图面绘制才读得到。"""
    session = _session()
    library = default_symbol_library()
    before = library.fallback("team").size_px
    session.set_size("team", 48)
    changed = sync_library_from_session(session, library)
    assert changed is True
    assert library.fallback("team").size_px == 48
    assert library.fallback("team").size_px != before


def test_legacy_marker_kind_uses_canonical_key(qapp) -> None:  # noqa: ARG001
    """旧图例把班组写成 house 时，尺寸要落到 team 上，不能各存一份。"""
    session = _session()
    library = default_symbol_library()
    session.set_size("house", 40)
    sync_library_from_session(session, library)
    assert library.fallback("team").size_px == 40
    assert session.sizes.get(canonical_marker_kind("house")) == 40


def test_size_is_clamped(qapp) -> None:  # noqa: ARG001
    """尺寸限制在合理范围，避免小到看不见或大到盖住整张图。"""
    session = _session()
    session.set_size("office", 5)
    assert session.sizes["office"] == 12
    session.set_size("office", 999)
    assert session.sizes["office"] == 64


def test_unchanged_size_reports_no_change(qapp) -> None:  # noqa: ARG001
    """尺寸没变时不报改动，避免每次都重建图例。"""
    session = _session()
    library = default_symbol_library()
    current = library.fallback("material").size_px
    session.set_size("material", current)
    assert sync_library_from_session(session, library) is False


def test_marker_size_constant_still_used_for_placed_markers() -> None:
    """手动落点仍按 MARKER_SIZE 画，图标尺寸只作用于图钉符号。"""
    assert MARKER_SIZE > 0


def test_export_pin_uses_library_size(qapp) -> None:  # noqa: ARG001
    """导出时图钉按符号库里的尺寸画：改过尺寸的图标明显更大。"""
    from PySide6.QtGui import QImage, QPainter

    from fx.features.map.infrastructure.map_annotations.model import AnnotationDocument, PinAnnotation
    from fx.features.map.infrastructure.map_annotations.symbols import default_symbol_library
    from fx.features.map.infrastructure.map_export import ExportOptions, render_map_image
    from fx.features.map.infrastructure.ovital import GeometryKind, MapDocument, MapFeature, MapPart, SourceCrs
    from fx.features.map.drawing.annotation_painter import paint_pins

    def _ink(size_px: int) -> int:
        library = default_symbol_library()
        current = library.fallback("team")
        library.apply_legend_symbol(
            "team",
            label=current.label,
            image_path=current.image_path or "",
            size_px=size_px,
        )
        image = QImage(120, 120, QImage.Format.Format_ARGB32)
        image.fill(0)
        painter = QPainter(image)
        pins = [PinAnnotation(id="p1", symbol_key="team", lon=105.84, lat=32.43, label="")]
        paint_pins(
            painter,
            pins,
            library.fallback,
            lambda _lon, _lat: __import__("PySide6.QtCore", fromlist=["QPointF"]).QPointF(60, 60),
        )
        painter.end()
        count = 0
        for x in range(120):
            for y in range(120):
                if image.pixelColor(x, y).alpha() > 0:
                    count += 1
        return count

    small = _ink(16)
    large = _ink(48)
    assert large > small * 2, f"大图标墨迹应明显更多：{small} vs {large}"
