"""跨越封网 Port 的基础设施 Adapter。"""

from __future__ import annotations

from typing import Any

from fx.core.vfs.service import VirtualFsService
from fx.features.crossing_net.domain.crossing_net import (
    CrossingNetPrefs,
    CrossingPointKind,
    XY,
)
from fx.features.crossing_net.infrastructure.batch_spans import (
    create_span_folders_from_table,
    rename_span,
)
from fx.features.crossing_net.infrastructure.document_clone import clone_cad_document
from fx.features.crossing_net.infrastructure.draw import add_distance_dimension, draw_crossing_net
from fx.features.crossing_net.infrastructure.points_store import (
    build_crossing_point_bytes,
    ensure_rope_tension_headers,
    load_crossing_points,
    read_points_from_bytes,
    save_crossing_point,
    save_crossing_point_bytes,
)
from fx.features.crossing_net.infrastructure.scene_rules import has_feature
from fx.features.crossing_net.infrastructure.scene import (
    find_data_workbook_node,
    find_source_dwg_node,
    inspect_crossing_scene,
    resolve_crossing_scene,
    save_result_docx,
    save_result_dwg,
)
from fx.features.crossing_net.infrastructure.word_export import build_crossing_net_docx


class CrossingNetAdapter:
    """把现有基础设施函数接到 :class:`CrossingNetPort`。"""

    def inspect_scene(self, vfs: VirtualFsService, dwg_node_id: str, prefs: CrossingNetPrefs) -> Any:
        return inspect_crossing_scene(vfs, dwg_node_id, prefs)

    def resolve_scene(self, vfs: VirtualFsService, dwg_node_id: str, prefs: CrossingNetPrefs) -> Any:
        return resolve_crossing_scene(vfs, dwg_node_id, prefs)

    def node_has_feature(
        self,
        vfs: VirtualFsService,
        node_id: str,
        feature_id: str,
        rules: Any = None,
    ) -> bool:
        return has_feature(vfs, node_id, feature_id, rules)

    def find_data_workbook_node(
        self,
        vfs: VirtualFsService,
        prefs: CrossingNetPrefs,
        scene_folder_id: str | None,
    ) -> Any:
        return find_data_workbook_node(vfs, prefs, scene_folder_id)

    def find_source_dwg_node(self, vfs: VirtualFsService, node_id: str) -> Any:
        return find_source_dwg_node(vfs, node_id)

    def save_result_dwg(self, vfs: VirtualFsService, context: Any, document: object) -> Any:
        return save_result_dwg(vfs, context, document)

    def save_result_docx(self, vfs: VirtualFsService, context: Any, payload: bytes) -> Any:
        return save_result_docx(vfs, context, payload)

    def load_points(
        self,
        vfs: VirtualFsService,
        workbook_id: str,
        span_name: str,
        prefs: CrossingNetPrefs,
    ) -> Any:
        return load_crossing_points(vfs, workbook_id, span_name, prefs)

    def save_point(
        self,
        vfs: VirtualFsService,
        workbook_id: str,
        span_name: str,
        kind: CrossingPointKind,
        point: XY,
        prefs: CrossingNetPrefs,
    ) -> Any:
        return save_crossing_point(vfs, workbook_id, span_name, kind, point, prefs)

    def save_point_bytes(
        self,
        data: bytes,
        filename: str,
        span_name: str,
        kind: CrossingPointKind,
        point: XY,
        prefs: CrossingNetPrefs,
    ) -> tuple[Any, bytes]:
        return save_crossing_point_bytes(data, filename, span_name, kind, point, prefs)

    def build_point_bytes(
        self,
        data: bytes,
        filename: str,
        span_name: str,
        kind: CrossingPointKind,
        point: XY,
        prefs: CrossingNetPrefs,
    ) -> tuple[Any, bytes]:
        return build_crossing_point_bytes(data, filename, span_name, kind, point, prefs)

    def read_points_from_bytes(
        self,
        data: bytes,
        filename: str,
        span_name: str,
        prefs: CrossingNetPrefs,
    ) -> Any:
        return read_points_from_bytes(data, filename, span_name, prefs)

    def ensure_rope_tension_headers(
        self,
        vfs: VirtualFsService,
        workbook_id: str,
        prefs: CrossingNetPrefs,
    ) -> Any:
        return ensure_rope_tension_headers(vfs, workbook_id, prefs)

    def create_span_folders_from_table(
        self,
        vfs: VirtualFsService,
        prefs: CrossingNetPrefs,
        scene_folder_id: str | None = None,
    ) -> Any:
        return create_span_folders_from_table(vfs, prefs, scene_folder_id)

    def rename_span(
        self,
        vfs: VirtualFsService,
        prefs: CrossingNetPrefs,
        old_name: str,
        new_name: str,
        scene_folder_id: str | None = None,
    ) -> Any:
        return rename_span(vfs, prefs, old_name, new_name, scene_folder_id)

    def draw(self, document: object, table: Any, prefs: CrossingNetPrefs) -> Any:
        return draw_crossing_net(document, table, prefs)

    def add_distance_dimension(self, document: object, a: XY, b: XY, prefs: CrossingNetPrefs) -> Any:
        return add_distance_dimension(document, a, b, prefs)

    def clone_document(self, document: object, *, suffix: str = ".dxf") -> object:
        return clone_cad_document(document, suffix=suffix)

    def build_docx(self, *, title: str, png_bytes: bytes, caption: str = "") -> bytes:
        return build_crossing_net_docx(title=title, png_bytes=png_bytes, caption=caption)
