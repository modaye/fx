"""跨越封网 Application API。

Presentation 和其他 Feature 只通过这里调用用例，不直接依赖基础设施模块。
"""

from fx.features.crossing_net.infrastructure.batch_spans import (
    BatchCreateResult,
    SpanRenameResult,
    create_span_folders_from_table,
    rename_span,
)
from fx.features.crossing_net.infrastructure.document_clone import clone_cad_document
from fx.features.crossing_net.infrastructure.draw import (
    CrossingNetDrawResult,
    add_distance_dimension,
    draw_crossing_net,
)
from fx.features.crossing_net.infrastructure.points_store import (
    CrossingPointsTable,
    build_crossing_point_bytes,
    ensure_rope_tension_headers,
    load_crossing_points,
    read_points_from_bytes,
    save_crossing_point,
    save_crossing_point_bytes,
)
from fx.features.crossing_net.infrastructure.scene import (
    CrossingSceneContext,
    find_data_workbook_node,
    find_source_dwg_node,
    inspect_crossing_scene,
    resolve_crossing_scene,
    save_result_docx,
    save_result_dwg,
)
from fx.features.crossing_net.infrastructure.word_export import (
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
    "build_crossing_point_bytes",
    "clone_cad_document",
    "create_span_folders_from_table",
    "draw_crossing_net",
    "ensure_rope_tension_headers",
    "find_data_workbook_node",
    "find_source_dwg_node",
    "grab_widget_png",
    "inspect_crossing_scene",
    "load_crossing_points",
    "read_points_from_bytes",
    "rename_span",
    "render_canvas_png",
    "resolve_crossing_scene",
    "save_crossing_point",
    "save_crossing_point_bytes",
    "save_result_docx",
    "save_result_dwg",
]
