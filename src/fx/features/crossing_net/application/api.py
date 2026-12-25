"""跨越封网 Application API。

Presentation 和其他 Feature 只通过这里调用用例和稳定 DTO。
纯解析函数留在基础设施，经 Port 转出，不包装成空 Use Case。
Qt 截图由 Presentation 入口提供。
"""

from __future__ import annotations

from typing import Any

from fx.features.crossing_net.application.dtos import (
    BatchCreateResult,
    CrossingNetDrawResult,
    CrossingPointsTable,
    CrossingSceneContext,
    SpanRenameResult,
)
from fx.features.crossing_net.application.ports.crossing_net import CrossingNetPort
from fx.features.crossing_net.application.use_cases.crossing_net import (
    CreateSpans,
    ExportResult,
    GenerateResult,
    InspectScene,
    SavePoint,
)
from fx.features.crossing_net.domain.crossing_net import (
    CrossingNetPrefs,
    CrossingPointKind,
    XY,
)
from fx.features.crossing_net.settings import (
    read_crossing_net_prefs,
    read_scene_rules,
)


def _port() -> CrossingNetPort:
    from fx.features.crossing_net.composition import crossing_net_port

    return crossing_net_port()


def inspect_crossing_scene(vfs: Any, dwg_node_id: str, prefs: CrossingNetPrefs) -> Any:
    """解析图纸路径的场景匹配结果。"""
    return InspectScene(_port()).inspect(vfs, dwg_node_id, prefs)


def resolve_crossing_scene(vfs: Any, dwg_node_id: str, prefs: CrossingNetPrefs) -> Any:
    """解析 DWG 节点是否处于跨越封网场景。"""
    return InspectScene(_port()).resolve(vfs, dwg_node_id, prefs)


def has_feature(
    vfs: Any,
    node_id: str,
    feature_id: str,
    rules: Any = None,
) -> bool:
    """节点祖先路径是否激活某场景功能开关。"""
    return InspectScene(_port()).has_feature(vfs, node_id, feature_id, rules)


def find_data_workbook_node(vfs: Any, prefs: CrossingNetPrefs, scene_folder_id: str | None) -> Any:
    """查找含跨越封网表的数据工作簿。"""
    return InspectScene(_port()).find_workbook(vfs, prefs, scene_folder_id)


def find_source_dwg_node(vfs: Any, node_id: str) -> Any:
    """查找场景对应的原始 DWG 节点。"""
    return InspectScene(_port()).find_source_dwg(vfs, node_id)


def load_crossing_points(vfs: Any, workbook_id: str, span_name: str, prefs: CrossingNetPrefs) -> Any:
    """读取某一档号的点位表。"""
    return SavePoint(_port()).load(vfs, workbook_id, span_name, prefs)


def save_crossing_point(
    vfs: Any,
    workbook_id: str,
    span_name: str,
    kind: CrossingPointKind,
    point: XY,
    prefs: CrossingNetPrefs,
) -> Any:
    """把一个点位写回工作区点位表。"""
    return SavePoint(_port()).save(vfs, workbook_id, span_name, kind, point, prefs)


def save_crossing_point_bytes(
    data: bytes,
    filename: str,
    span_name: str,
    kind: CrossingPointKind,
    point: XY,
    prefs: CrossingNetPrefs,
) -> tuple[Any, bytes]:
    """在内存工作簿字节上写入一个点位。"""
    return SavePoint(_port()).save_bytes(data, filename, span_name, kind, point, prefs)


def build_crossing_point_bytes(
    data: bytes,
    filename: str,
    span_name: str,
    kind: CrossingPointKind,
    point: XY,
    prefs: CrossingNetPrefs,
) -> tuple[Any, bytes]:
    """按点位表结构生成写回字节。编码细节留在基础设施。"""
    return _port().build_point_bytes(data, filename, span_name, kind, point, prefs)


def read_points_from_bytes(
    data: bytes,
    filename: str,
    span_name: str,
    prefs: CrossingNetPrefs,
) -> Any:
    """从工作簿字节解析点位。纯解析，不包装成 Use Case。"""
    return _port().read_points_from_bytes(data, filename, span_name, prefs)


def ensure_rope_tension_headers(vfs: Any, workbook_id: str, prefs: CrossingNetPrefs) -> Any:
    """确保点位表含索力列表头。"""
    return SavePoint(_port()).ensure_headers(vfs, workbook_id, prefs)


def create_span_folders_from_table(
    vfs: Any,
    prefs: CrossingNetPrefs,
    scene_folder_id: str | None = None,
) -> Any:
    """按点位表批量创建档号文件夹。"""
    return CreateSpans(_port()).create_from_table(vfs, prefs, scene_folder_id)


def rename_span(
    vfs: Any,
    prefs: CrossingNetPrefs,
    old_name: str,
    new_name: str,
    scene_folder_id: str | None = None,
) -> Any:
    """重命名档号并同步文件夹与点位表。"""
    return CreateSpans(_port()).rename(vfs, prefs, old_name, new_name, scene_folder_id)


def draw_crossing_net(document: object, table: Any, prefs: CrossingNetPrefs) -> Any:
    """把跨越封网几何写入 CAD 文档。"""
    return GenerateResult(_port()).draw(document, table, prefs)


def add_distance_dimension(document: object, a: XY, b: XY, prefs: CrossingNetPrefs) -> Any:
    """在图上补一段距离标注。"""
    return GenerateResult(_port()).add_distance(document, a, b, prefs)


def clone_cad_document(document: object, *, suffix: str = ".dxf") -> object:
    """复制一份独立的 CAD 文档。"""
    return GenerateResult(_port()).clone_document(document, suffix=suffix)


def save_result_dwg(vfs: Any, context: Any, document: object) -> Any:
    """把成果 DWG 写回工作区。"""
    return ExportResult(_port()).save_dwg(vfs, context, document)


def save_result_docx(vfs: Any, context: Any, payload: bytes) -> Any:
    """把成果 Word 写回工作区。"""
    return ExportResult(_port()).save_docx(vfs, context, payload)


def build_crossing_net_docx(*, title: str, png_bytes: bytes, caption: str = "") -> bytes:
    """生成仅含标题与示意图的 docx。"""
    return ExportResult(_port()).build_docx(title=title, png_bytes=png_bytes, caption=caption)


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
    "has_feature",
    "inspect_crossing_scene",
    "load_crossing_points",
    "read_crossing_net_prefs",
    "read_points_from_bytes",
    "read_scene_rules",
    "rename_span",
    "resolve_crossing_scene",
    "save_crossing_point",
    "save_crossing_point_bytes",
    "save_result_docx",
    "save_result_dwg",
]
