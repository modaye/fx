"""跨越封网：场景解析、点位表读写、CAD 绘制与 Word 导出。"""

from fx.services.crossing_net.batch_spans import (
    BatchCreateResult,
    SpanRenameResult,
    create_span_folders_from_table,
    rename_span,
)
from fx.services.crossing_net.document_clone import clone_cad_document
from fx.services.crossing_net.draw import (
    CrossingNetDrawResult,
    add_distance_dimension,
    draw_crossing_net,
)
from fx.services.crossing_net.points_store import (
    CrossingPointsTable,
    build_crossing_point_bytes,
    ensure_rope_tension_headers,
    load_crossing_points,
    save_crossing_point,
    save_crossing_point_bytes,
)
from fx.services.crossing_net.scene import (
    CrossingSceneContext,
    find_data_workbook_node,
    find_source_dwg_node,
    inspect_crossing_scene,
    resolve_crossing_scene,
    save_result_docx,
    save_result_dwg,
)
from fx.services.crossing_net.word_export import (
    build_crossing_net_docx,
    grab_widget_png,
    render_canvas_png,
)

__all__ = [
    "BatchCreateResult",
    "CrossingNetDrawResult",
    "CrossingPointsTable",
    "CrossingSceneContext",
    "SpanRenameResult",
    "add_distance_dimension",
    "build_crossing_net_docx",
    "clone_cad_document",
    "create_span_folders_from_table",
    "draw_crossing_net",
    "ensure_rope_tension_headers",
    "find_data_workbook_node",
    "find_source_dwg_node",
    "grab_widget_png",
    "inspect_crossing_scene",
    "load_crossing_points",
    "build_crossing_point_bytes",
    "rename_span",
    "render_canvas_png",
    "resolve_crossing_scene",
    "save_crossing_point",
    "save_crossing_point_bytes",
    "save_result_docx",
    "save_result_dwg",
]
