"""跨越封网应用用例：场景、点位、建跨、绘图与成果导出。"""

from __future__ import annotations

from typing import Any

from fx.core.vfs.service import VirtualFsService
from fx.features.crossing_net.application.ports.crossing_net import CrossingNetPort
from fx.features.crossing_net.domain.crossing_net import (
    CrossingNetPrefs,
    CrossingPointKind,
    CrossingSceneMatch,
    XY,
)


class InspectScene:
    """检查图纸是否落在跨越封网场景，并解析场景上下文。"""

    def __init__(self, port: CrossingNetPort) -> None:
        self._port = port

    def inspect(
        self,
        vfs: VirtualFsService,
        dwg_node_id: str,
        prefs: CrossingNetPrefs,
    ) -> tuple[CrossingSceneMatch, tuple[str, ...]] | None:
        return self._port.inspect_scene(vfs, dwg_node_id, prefs)

    def resolve(
        self,
        vfs: VirtualFsService,
        dwg_node_id: str,
        prefs: CrossingNetPrefs,
    ) -> Any:
        return self._port.resolve_scene(vfs, dwg_node_id, prefs)

    def has_feature(
        self,
        vfs: VirtualFsService,
        node_id: str,
        feature_id: str,
        rules: Any = None,
    ) -> bool:
        return self._port.node_has_feature(vfs, node_id, feature_id, rules)

    def find_workbook(
        self,
        vfs: VirtualFsService,
        prefs: CrossingNetPrefs,
        scene_folder_id: str | None,
    ) -> Any:
        return self._port.find_data_workbook_node(vfs, prefs, scene_folder_id)

    def find_source_dwg(self, vfs: VirtualFsService, node_id: str) -> Any:
        return self._port.find_source_dwg_node(vfs, node_id)


class SavePoint:
    """读取或写回某一档号的跨越点位。"""

    def __init__(self, port: CrossingNetPort) -> None:
        self._port = port

    def load(
        self,
        vfs: VirtualFsService,
        workbook_id: str,
        span_name: str,
        prefs: CrossingNetPrefs,
    ) -> Any:
        return self._port.load_points(vfs, workbook_id, span_name, prefs)

    def save(
        self,
        vfs: VirtualFsService,
        workbook_id: str,
        span_name: str,
        kind: CrossingPointKind,
        point: XY,
        prefs: CrossingNetPrefs,
    ) -> Any:
        return self._port.save_point(vfs, workbook_id, span_name, kind, point, prefs)

    def save_bytes(
        self,
        data: bytes,
        filename: str,
        span_name: str,
        kind: CrossingPointKind,
        point: XY,
        prefs: CrossingNetPrefs,
    ) -> tuple[Any, bytes]:
        return self._port.save_point_bytes(data, filename, span_name, kind, point, prefs)

    def ensure_headers(
        self,
        vfs: VirtualFsService,
        workbook_id: str,
        prefs: CrossingNetPrefs,
    ) -> Any:
        return self._port.ensure_rope_tension_headers(vfs, workbook_id, prefs)


class CreateSpans:
    """按点位表批量建档，或重命名已有档号。"""

    def __init__(self, port: CrossingNetPort) -> None:
        self._port = port

    def create_from_table(
        self,
        vfs: VirtualFsService,
        prefs: CrossingNetPrefs,
        scene_folder_id: str | None = None,
    ) -> Any:
        return self._port.create_span_folders_from_table(vfs, prefs, scene_folder_id)

    def rename(
        self,
        vfs: VirtualFsService,
        prefs: CrossingNetPrefs,
        old_name: str,
        new_name: str,
        scene_folder_id: str | None = None,
    ) -> Any:
        return self._port.rename_span(vfs, prefs, old_name, new_name, scene_folder_id)


class GenerateResult:
    """把点位表画进工作副本，并准备示意图。"""

    def __init__(self, port: CrossingNetPort) -> None:
        self._port = port

    def draw(self, document: object, table: Any, prefs: CrossingNetPrefs) -> Any:
        return self._port.draw(document, table, prefs)

    def add_distance(self, document: object, a: XY, b: XY, prefs: CrossingNetPrefs) -> Any:
        return self._port.add_distance_dimension(document, a, b, prefs)

    def clone_document(self, document: object, *, suffix: str = ".dxf") -> object:
        return self._port.clone_document(document, suffix=suffix)


class ExportResult:
    """把成果 DWG / Word 写回工作区。"""

    def __init__(self, port: CrossingNetPort) -> None:
        self._port = port

    def save_dwg(self, vfs: VirtualFsService, context: Any, document: object) -> Any:
        return self._port.save_result_dwg(vfs, context, document)

    def save_docx(self, vfs: VirtualFsService, context: Any, payload: bytes) -> Any:
        return self._port.save_result_docx(vfs, context, payload)

    def build_docx(self, *, title: str, png_bytes: bytes, caption: str = "") -> bytes:
        return self._port.build_docx(title=title, png_bytes=png_bytes, caption=caption)
