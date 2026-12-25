"""按表批量建档、档号文件夹与数据表同步。"""

from __future__ import annotations

from dataclasses import dataclass
from io import BytesIO

from loguru import logger
from fx.features.crossing_net.domain.crossing_net import CrossingNetPrefs, normalize_prefs
from fx.domain.dtos import NodeDTO
from fx.features.crossing_net.infrastructure.points_store import (
    _cached_sheet,
    _ensure_headers,
    _ensure_sheet,
    _load_workbook_pair,
)
from fx.features.crossing_net.infrastructure.scene import find_data_workbook_node
from fx.services.excel_workbook_editor import restore_untouched_formula_caches_after_openpyxl_save
from fx.features.crossing_net.infrastructure.sheet_layout import (
    find_sheet_name,
    find_span_row,
    iter_span_rows,
    normalize_header_text,
    resolve_sheet_layout,
)
from fx.core.vfs.service import ROOT_NODE_ID, VirtualFsService

_LOG = "[crossing-net]"


@dataclass(frozen=True, slots=True)
class BatchCreateResult:
    """批量建档摘要。"""

    created_spans: tuple[str, ...]
    skipped_spans: tuple[str, ...]
    scene_folder_id: str


@dataclass(frozen=True, slots=True)
class SpanRenameResult:
    """档号重命名摘要。"""

    old_name: str
    new_name: str
    folder_renamed: bool
    table_updated: bool


def list_span_names_from_workbook(
    vfs: VirtualFsService,
    workbook_node: NodeDTO,
    prefs: CrossingNetPrefs,
) -> list[str]:
    """读取点位表中的全部档号（去重、保序）。"""
    prefs = normalize_prefs(prefs)
    data = vfs.read_file_bytes(workbook_node.id)
    wb, cached = _load_workbook_pair(data, workbook_node.name)
    try:
        sheet_name = find_sheet_name(list(wb.sheetnames), prefs.workbook_sheet_name)
        if sheet_name is None:
            return []
        ws = wb[sheet_name]
        cached_ws = _cached_sheet(cached, prefs)
        layout = resolve_sheet_layout(ws, prefs)
        span_col = layout.column(prefs.span_column_header)
        if span_col is None:
            return []
        names: list[str] = []
        seen: set[str] = set()
        for _row, name in iter_span_rows(ws, layout, span_col, cached_ws):
            if name in seen:
                continue
            seen.add(name)
            names.append(name)
        return names
    finally:
        wb.close()
        if cached is not None:
            cached.close()


def ensure_scene_folder(
    vfs: VirtualFsService,
    prefs: CrossingNetPrefs,
    scene_folder_id: str | None = None,
) -> NodeDTO:
    """确保场景根文件夹存在。已有场景 id 时用那一个，否则在工作区里查找或新建。"""
    prefs = normalize_prefs(prefs)
    if scene_folder_id:
        found = vfs.get(scene_folder_id)
        if found is not None and found.is_folder:
            return found
    located = _find_scene_folder(vfs, prefs.scene_folder_name)
    if located is not None:
        return located
    return vfs.create_folder(ROOT_NODE_ID, prefs.scene_folder_name)


def _find_scene_folder(vfs: VirtualFsService, name: str) -> NodeDTO | None:
    """按名称在工作区里找场景文件夹。根下没有时继续看一层子目录。"""
    direct = vfs.find_child_folder_by_name(ROOT_NODE_ID, name)
    if direct is not None:
        return direct
    for child in vfs.list_children(ROOT_NODE_ID):
        if not child.is_folder:
            continue
        nested = vfs.find_child_folder_by_name(child.id, name)
        if nested is not None:
            return nested
    return None


def ensure_span_tree(
    vfs: VirtualFsService,
    scene_folder_id: str,
    span_name: str,
    prefs: CrossingNetPrefs,
) -> tuple[NodeDTO, bool]:
    """确保 ``场景/档号/初始|结果`` 存在。返回 (档号文件夹, 是否新建档号夹)。"""
    prefs = normalize_prefs(prefs)
    created = False
    span_folder = vfs.find_child_folder_by_name(scene_folder_id, span_name)
    if span_folder is None:
        span_folder = vfs.create_folder(scene_folder_id, span_name)
        created = True
    if vfs.find_child_folder_by_name(span_folder.id, prefs.source_folder_name) is None:
        vfs.create_folder(span_folder.id, prefs.source_folder_name)
    if vfs.find_child_folder_by_name(span_folder.id, prefs.result_folder_name) is None:
        vfs.create_folder(span_folder.id, prefs.result_folder_name)
    return span_folder, created


def create_span_folders_from_table(
    vfs: VirtualFsService,
    prefs: CrossingNetPrefs,
    *,
    workbook_node: NodeDTO | None = None,
    scene_folder_id: str | None = None,
) -> BatchCreateResult:
    """按点位表档号批量创建目录树。"""
    prefs = normalize_prefs(prefs)
    scene = ensure_scene_folder(vfs, prefs, scene_folder_id)
    book = workbook_node or find_data_workbook_node(vfs, prefs, scene.id)
    if book is None:
        raise FileNotFoundError("未找到含「跨越封网」表的数据工作簿")
    spans = list_span_names_from_workbook(vfs, book, prefs)
    created: list[str] = []
    skipped: list[str] = []
    for name in spans:
        _folder, was_new = ensure_span_tree(vfs, scene.id, name, prefs)
        if was_new:
            created.append(name)
        else:
            skipped.append(name)
    logger.info(
        "{} 按表建档 scene={} created={} skipped={}",
        _LOG,
        prefs.scene_folder_name,
        len(created),
        len(skipped),
    )
    return BatchCreateResult(
        created_spans=tuple(created),
        skipped_spans=tuple(skipped),
        scene_folder_id=scene.id,
    )


def rename_span(
    vfs: VirtualFsService,
    prefs: CrossingNetPrefs,
    *,
    old_name: str,
    new_name: str,
    workbook_node: NodeDTO | None = None,
    scene_folder_id: str | None = None,
) -> SpanRenameResult:
    """同时改档号文件夹名与数据表档号列（通用联动）。"""
    prefs = normalize_prefs(prefs)
    old_name = old_name.strip()
    new_name = new_name.strip()
    if not old_name or not new_name:
        raise ValueError("旧档号与新档号都不能为空")
    if old_name == new_name:
        return SpanRenameResult(old_name, new_name, False, False)

    scene = ensure_scene_folder(vfs, prefs, scene_folder_id)
    folder_renamed = False
    span_folder = vfs.find_child_folder_by_name(scene.id, old_name)
    if span_folder is not None:
        conflict = vfs.find_child_folder_by_name(scene.id, new_name)
        if conflict is not None:
            raise ValueError(f"目标档号文件夹已存在：{new_name}")
        vfs.rename(span_folder.id, new_name)
        folder_renamed = True

    book = workbook_node or find_data_workbook_node(vfs, prefs, scene.id)
    table_updated = False
    if book is not None:
        table_updated = _rename_span_in_workbook(vfs, book, prefs, old_name, new_name)

    logger.info(
        "{} 档号重命名 {} → {} folder={} table={}",
        _LOG,
        old_name,
        new_name,
        folder_renamed,
        table_updated,
    )
    return SpanRenameResult(old_name, new_name, folder_renamed, table_updated)


def _rename_span_in_workbook(
    vfs: VirtualFsService,
    workbook_node: NodeDTO,
    prefs: CrossingNetPrefs,
    old_name: str,
    new_name: str,
) -> bool:
    data = vfs.read_file_bytes(workbook_node.id)
    wb, cached = _load_workbook_pair(data, workbook_node.name)
    try:
        ws = _ensure_sheet(wb, prefs)
        cached_ws = _cached_sheet(cached, prefs)
        headers = _ensure_headers(ws, prefs)
        layout = resolve_sheet_layout(ws, prefs)
        span_col = headers[normalize_header_text(prefs.span_column_header)]
        changed = False
        row = find_span_row(ws, layout, span_col, old_name, cached_ws)
        if row is not None:
            ws.cell(row=row, column=span_col, value=new_name)
            changed = True
        if changed:
            out = BytesIO()
            wb.save(out)
            vfs.write_file_bytes(
                workbook_node.id,
                restore_untouched_formula_caches_after_openpyxl_save(data, out.getvalue()),
            )
        return changed
    finally:
        wb.close()
        if cached is not None:
            cached.close()


__all__ = [
    "BatchCreateResult",
    "SpanRenameResult",
    "create_span_folders_from_table",
    "ensure_scene_folder",
    "ensure_span_tree",
    "list_span_names_from_workbook",
    "rename_span",
]
