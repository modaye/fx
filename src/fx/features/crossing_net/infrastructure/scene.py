"""跨越封网场景：从 VFS 节点解析档号路径，并落结果 DWG。"""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from tempfile import TemporaryDirectory

from loguru import logger

from fx.features.crossing_net.domain.crossing_net import (
    CrossingNetPrefs,
    CrossingSceneMatch,
    match_scene_from_names,
    normalize_prefs,
    result_docx_filename,
    result_dwg_filename,
)
from fx.domain.dtos import NodeDTO
from fx.core.vfs.service import ROOT_NODE_ID, VirtualFsService

_LOG = "[crossing-net]"


@dataclass(frozen=True, slots=True)
class CrossingSceneContext:
    """已命中场景时的完整上下文。"""

    match: CrossingSceneMatch
    prefs: CrossingNetPrefs
    dwg_node: NodeDTO
    data_workbook: NodeDTO | None = None


def _ancestor_chain(vfs: VirtualFsService, node_id: str) -> tuple[list[str], list[str]]:
    """返回 (根→叶 名称含文件名, 根→叶 id 含文件)。"""
    names: list[str] = []
    ids: list[str] = []
    cur = vfs.get(node_id)
    guard = 0
    while cur is not None and guard < 64:
        if cur.id != ROOT_NODE_ID:
            names.append(cur.name)
            ids.append(cur.id)
        parent_id = cur.parent_id
        if not parent_id:
            break
        cur = vfs.get(parent_id)
        guard += 1
    names.reverse()
    ids.reverse()
    return names, ids


def inspect_crossing_scene(
    vfs: VirtualFsService,
    dwg_node_id: str,
    prefs: CrossingNetPrefs,
) -> tuple[CrossingSceneMatch, tuple[str, ...]] | None:
    """解析图纸路径的场景匹配结果，未命中时也返回原因。

    返回 ``(match, 根到叶路径名)``；节点不是文件时返回 ``None``。
    """
    prefs = normalize_prefs(prefs)
    node = vfs.get(dwg_node_id)
    if node is None or not node.is_file:
        return None
    names, ids = _ancestor_chain(vfs, dwg_node_id)
    folder_names = names[:-1] if names else []
    folder_ids = ids[:-1] if ids else []
    matched = match_scene_from_names(
        folder_names,
        prefs,
        dwg_node_id=dwg_node_id,
        ancestor_ids_root_to_leaf=folder_ids,
    )
    if not matched.matched:
        logger.debug("{} 未命中场景: {} path={}", _LOG, matched.reason, " / ".join(names))
    return matched, tuple(names)


def resolve_crossing_scene(
    vfs: VirtualFsService,
    dwg_node_id: str,
    prefs: CrossingNetPrefs,
) -> CrossingSceneContext | None:
    """解析 DWG 节点是否处于跨越封网场景；未命中返回 ``None``。"""
    prefs = normalize_prefs(prefs)
    inspected = inspect_crossing_scene(vfs, dwg_node_id, prefs)
    if inspected is None:
        return None
    matched, _names = inspected
    if not matched.matched:
        return None
    node = vfs.get(dwg_node_id)
    if node is None:
        return None
    workbook = find_data_workbook_node(vfs, prefs, matched.scene_folder_id)
    return CrossingSceneContext(
        match=matched,
        prefs=prefs,
        dwg_node=node,
        data_workbook=workbook,
    )


def find_data_workbook_node(
    vfs: VirtualFsService,
    prefs: CrossingNetPrefs,
    scene_folder_id: str | None,
) -> NodeDTO | None:
    """在「数据文件」目录或工作空间内查找含目标 sheet 的 xlsx/xlsm。"""
    prefs = normalize_prefs(prefs)
    candidates: list[NodeDTO] = []

    data_roots: list[str] = []
    if scene_folder_id:
        # 场景同级或上级常见「数据文件」
        scene = vfs.get(scene_folder_id)
        if scene is not None and scene.parent_id:
            parent = scene.parent_id
            for child in vfs.list_children(parent):
                if child.is_folder and child.name == prefs.data_folder_name:
                    data_roots.append(child.id)
            # 也在场景父级整棵下找名为数据文件的文件夹
        for child in vfs.list_children(ROOT_NODE_ID):
            if child.is_folder and child.name == prefs.data_folder_name:
                data_roots.append(child.id)

    seen_roots = list(dict.fromkeys(data_roots))
    for root_id in seen_roots:
        _collect_workbook_candidates(vfs, root_id, candidates, depth=0)

    if not candidates:
        _collect_workbook_candidates(vfs, ROOT_NODE_ID, candidates, depth=0, max_depth=4)

    sheet = prefs.workbook_sheet_name
    for node in candidates:
        if _workbook_has_sheet(vfs, node, sheet):
            return node
    # 必须含目标 sheet；勿回退到任意 xlsx，否则按表建档会静默得到空档号列表。
    return None


def _collect_workbook_candidates(
    vfs: VirtualFsService,
    folder_id: str,
    out: list[NodeDTO],
    *,
    depth: int,
    max_depth: int = 6,
) -> None:
    if depth > max_depth:
        return
    for child in vfs.list_children(folder_id):
        if child.is_file and child.name.lower().endswith((".xlsx", ".xlsm")):
            out.append(child)
        elif child.is_folder:
            _collect_workbook_candidates(
                vfs, child.id, out, depth=depth + 1, max_depth=max_depth
            )


def _workbook_has_sheet(vfs: VirtualFsService, node: NodeDTO, sheet_name: str) -> bool:
    """工作簿里是否有这张表。

    只解析 zip 里的 ``workbook.xml``，不把整本工作簿交给 openpyxl。
    大计算表整本打开要几百毫秒，找点位表时每个候选都要付一次，够点几次坐标了。
    """
    try:
        from fx.features.crossing_net.infrastructure.sheet_layout import find_sheet_name
        from fx.features.crossing_net.infrastructure.xlsx_cells import CrossingWorkbookView

        data = vfs.read_file_bytes(node.id)
        names = CrossingWorkbookView(data).sheet_names()
        return find_sheet_name(names, sheet_name) is not None
    except Exception as exc:  # noqa: BLE001
        logger.debug("{} 检查 sheet 失败 {}: {}", _LOG, node.name, exc)
        return False


def save_result_dwg(
    vfs: VirtualFsService,
    context: CrossingSceneContext,
    document: object,
) -> NodeDTO:
    """把 CAD 文档保存到档号下「结果」目录，覆盖同名文件。

    Args:
        vfs: 虚拟文件系统。
        context: 已解析场景。
        document: ``cadcore.CadDocument`` 实例。

    Returns:
        结果文件节点。
    """
    prefs = context.prefs
    span = context.match.span_name or "span"
    span_folder_id = context.match.span_folder_id
    if not span_folder_id:
        raise ValueError("缺少档号文件夹")

    result_folder = vfs.find_child_folder_by_name(span_folder_id, prefs.result_folder_name)
    if result_folder is None:
        result_folder = vfs.create_folder(span_folder_id, prefs.result_folder_name)

    filename = result_dwg_filename(span, prefs)
    with TemporaryDirectory(prefix="fx_crossing_net_") as tmp:
        path = Path(tmp) / filename
        document.save(str(path))  # type: ignore[attr-defined]
        payload = path.read_bytes()

    existing = vfs.find_child_file_by_name(result_folder.id, filename)
    if existing is not None:
        vfs.write_file_bytes(existing.id, payload)
        logger.info("{} 覆盖结果图 {} / {}", _LOG, span, filename)
        refreshed = vfs.get(existing.id)
        assert refreshed is not None
        return refreshed

    node = vfs.create_file(result_folder.id, filename, payload)
    logger.info("{} 新建结果图 {} / {}", _LOG, span, filename)
    return node


def ensure_result_folder(vfs: VirtualFsService, context: CrossingSceneContext):
    """确保档号下存在结果文件夹，返回该文件夹节点。"""
    span_folder_id = context.match.span_folder_id
    if not span_folder_id:
        raise ValueError("缺少档号文件夹")
    prefs = context.prefs
    result_folder = vfs.find_child_folder_by_name(span_folder_id, prefs.result_folder_name)
    if result_folder is None:
        result_folder = vfs.create_folder(span_folder_id, prefs.result_folder_name)
    return result_folder


def save_result_docx(
    vfs: VirtualFsService,
    context: CrossingSceneContext,
    docx_bytes: bytes,
) -> NodeDTO:
    """把封网示意图 Word 写入结果目录。"""
    result_folder = ensure_result_folder(vfs, context)
    filename = result_docx_filename(context.prefs)
    existing = vfs.find_child_file_by_name(result_folder.id, filename)
    if existing is not None:
        vfs.write_file_bytes(existing.id, docx_bytes)
        logger.info("{} 覆盖结果 Word {}", _LOG, filename)
        refreshed = vfs.get(existing.id)
        assert refreshed is not None
        return refreshed
    node = vfs.create_file(result_folder.id, filename, docx_bytes)
    logger.info("{} 新建结果 Word {}", _LOG, filename)
    return node


def find_source_dwg_node(
    vfs: VirtualFsService,
    context: CrossingSceneContext,
) -> NodeDTO | None:
    """定位同档「初始」目录下的图纸文件（优先当前节点，否则取第一个 dwg/dxf）。"""
    prefs = context.prefs
    span_folder_id = context.match.span_folder_id
    if not span_folder_id:
        return None
    source_folder = vfs.find_child_folder_by_name(span_folder_id, prefs.source_folder_name)
    if source_folder is None:
        return None
    if context.match.role == "source":
        return context.dwg_node
    for child in vfs.list_children(source_folder.id):
        if child.is_file and child.name.lower().endswith((".dwg", ".dxf")):
            return child
    return None


__all__ = [
    "CrossingSceneContext",
    "ensure_result_folder",
    "find_data_workbook_node",
    "find_source_dwg_node",
    "inspect_crossing_scene",
    "resolve_crossing_scene",
    "save_result_docx",
    "save_result_dwg",
]
