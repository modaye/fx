"""把共用会话里的图例写进符号库。

地图页和图幅预览都走这一处，设施图钉、图例格子和落点用同一套名称和图标。
"""

from __future__ import annotations

from fx.features.map.infrastructure.map_annotations.symbols import SymbolLibrary
from fx.features.map.infrastructure.map_export.sheet_edit import canonical_marker_kind
from fx.ui.map_sheet_session import MapSheetSession

__all__ = ["sync_library_from_session"]


def sync_library_from_session(session: MapSheetSession, library: SymbolLibrary) -> bool:
    """
    按会话覆盖符号库里的设施名称和图标。

    返回是否真的改过，调用方据此决定要不要刷新图例列表。
    """
    changed = False
    for cell in session.legend_cells:
        if cell.role != "marker":
            continue
        kind = canonical_marker_kind(cell.kind)
        symbol = library.fallback(kind)
        label = session.display_label(cell)
        if kind in session.icons:
            image_path = session.icons[kind]
        else:
            image_path = symbol.image_path or ""
        size_px = session.sizes.get(kind)
        same_size = size_px is None or size_px == symbol.size_px
        if label == symbol.label and image_path == (symbol.image_path or "") and same_size:
            continue
        if library.apply_legend_symbol(kind, label=label, image_path=image_path, size_px=size_px):
            changed = True
    return changed
