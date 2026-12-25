"""跨越封网用例依赖的端口。

Application 只认这些操作，不关心 Excel、CAD 或 Word 的具体实现。
"""

from __future__ import annotations

from typing import Any, Protocol

from fx.core.vfs.service import VirtualFsService
from fx.features.crossing_net.domain.crossing_net import (
    CrossingNetPrefs,
    CrossingPointKind,
    CrossingSceneMatch,
    XY,
)


class CrossingNetPort(Protocol):
    """跨越封网读写、场景解析、绘图与成果导出。"""

    def inspect_scene(
        self,
        vfs: VirtualFsService,
        dwg_node_id: str,
        prefs: CrossingNetPrefs,
    ) -> tuple[CrossingSceneMatch, tuple[str, ...]] | None: ...

    def resolve_scene(
        self,
        vfs: VirtualFsService,
        dwg_node_id: str,
        prefs: CrossingNetPrefs,
    ) -> Any: ...

    def node_has_feature(
        self,
        vfs: VirtualFsService,
        node_id: str,
        feature_id: str,
        rules: Any = None,
    ) -> bool: ...

    def find_data_workbook_node(
        self,
        vfs: VirtualFsService,
        prefs: CrossingNetPrefs,
        scene_folder_id: str | None,
    ) -> Any: ...

    def find_source_dwg_node(self, vfs: VirtualFsService, node_id: str) -> Any: ...

    def save_result_dwg(self, vfs: VirtualFsService, context: Any, document: object) -> Any: ...

    def save_result_docx(
        self,
        vfs: VirtualFsService,
        context: Any,
        payload: bytes,
    ) -> Any: ...

    def load_points(
        self,
        vfs: VirtualFsService,
        workbook_id: str,
        span_name: str,
        prefs: CrossingNetPrefs,
    ) -> Any: ...

    def save_point(
        self,
        vfs: VirtualFsService,
        workbook_id: str,
        span_name: str,
        kind: CrossingPointKind,
        point: XY,
        prefs: CrossingNetPrefs,
    ) -> Any: ...

    def save_point_bytes(
        self,
        data: bytes,
        filename: str,
        span_name: str,
        kind: CrossingPointKind,
        point: XY,
        prefs: CrossingNetPrefs,
    ) -> tuple[Any, bytes]: ...

    def build_point_bytes(
        self,
        data: bytes,
        filename: str,
        span_name: str,
        kind: CrossingPointKind,
        point: XY,
        prefs: CrossingNetPrefs,
    ) -> tuple[Any, bytes]: ...

    def read_points_from_bytes(
        self,
        data: bytes,
        filename: str,
        span_name: str,
        prefs: CrossingNetPrefs,
    ) -> Any: ...

    def ensure_rope_tension_headers(
        self,
        vfs: VirtualFsService,
        workbook_id: str,
        prefs: CrossingNetPrefs,
    ) -> Any: ...

    def create_span_folders_from_table(
        self,
        vfs: VirtualFsService,
        prefs: CrossingNetPrefs,
        scene_folder_id: str | None = None,
    ) -> Any: ...

    def rename_span(
        self,
        vfs: VirtualFsService,
        prefs: CrossingNetPrefs,
        old_name: str,
        new_name: str,
        scene_folder_id: str | None = None,
    ) -> Any: ...

    def draw(self, document: object, table: Any, prefs: CrossingNetPrefs) -> Any: ...

    def add_distance_dimension(self, document: object, a: XY, b: XY, prefs: CrossingNetPrefs) -> Any: ...

    def clone_document(self, document: object, *, suffix: str = ".dxf") -> object: ...

    def build_docx(self, *, title: str, png_bytes: bytes, caption: str = "") -> bytes: ...
