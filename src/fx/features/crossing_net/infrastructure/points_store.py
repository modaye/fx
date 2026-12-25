"""跨越封网点位：读写 Excel「跨越封网」表。"""

from __future__ import annotations

from dataclasses import dataclass, field
from io import BytesIO
from collections.abc import Callable
from typing import Any

from loguru import logger
from openpyxl import Workbook, load_workbook
from openpyxl.worksheet.worksheet import Worksheet

from fx.features.crossing_net.domain.crossing_net import (
    CrossingNetPrefs,
    CrossingPointField,
    CrossingPointKind,
    POINT_FIELDS,
    ROPE_TENSION_FIELDS,
    ROPE_TENSION_HEADERS,
    RopeTensionValue,
    XY,
    normalize_prefs,
    visible_point_fields,
)
from fx.domain.dtos import NodeDTO
from fx.features.crossing_net.infrastructure.sheet_layout import (
    CrossingSheetLayout,
    cell_display_value,
    find_sheet_name,
    iter_span_rows,
    next_append_row,
    normalize_header_text,
    resolve_sheet_layout,
)
from fx.features.crossing_net.infrastructure.xlsx_cells import (
    CrossingSheetView,
    CrossingWorkbookView,
)
from fx.features.crossing_net.infrastructure.xlsx_point_write import try_write_existing_point_cells
from fx.services.excel_workbook_editor import restore_untouched_formula_caches_after_openpyxl_save
from fx.core.vfs.service import VirtualFsService

_LOG = "[crossing-net]"
_POINT_EPS = 1e-6


@dataclass
class CrossingPointsTable:
    """某一档号在点位表中的一行。"""

    span_name: str
    points: dict[CrossingPointKind, XY] = field(default_factory=dict)
    rope_tensions: list[RopeTensionValue] = field(default_factory=list)
    scale_x: float | None = None
    scale_y: float | None = None
    bearing_sag: float | None = None
    row_1based: int | None = None


def load_crossing_points(
    vfs: VirtualFsService,
    workbook_node: NodeDTO,
    span_name: str,
    prefs: CrossingNetPrefs,
) -> CrossingPointsTable:
    """读取指定档号的点位；无行时返回空点集。"""
    prefs = normalize_prefs(prefs)
    data = vfs.read_file_bytes(workbook_node.id)
    return read_points_from_bytes(data, workbook_node.name, span_name, prefs)


def save_crossing_point(
    vfs: VirtualFsService,
    workbook_node: NodeDTO,
    span_name: str,
    kind: CrossingPointKind,
    point: XY,
    prefs: CrossingNetPrefs,
    *,
    cached_bytes: bytes | None = None,
) -> CrossingPointsTable:
    """写入（或追加）某一档号的一个点位坐标，并写回 VFS。"""
    table, _saved = save_crossing_point_bytes(
        vfs,
        workbook_node,
        span_name,
        kind,
        point,
        prefs,
        cached_bytes=cached_bytes,
    )
    return table


def save_crossing_point_bytes(
    vfs: VirtualFsService,
    workbook_node: NodeDTO,
    span_name: str,
    kind: CrossingPointKind,
    point: XY,
    prefs: CrossingNetPrefs,
    *,
    cached_bytes: bytes | None = None,
) -> tuple[CrossingPointsTable, bytes]:
    """
    写入点位，并返回回读结果与写回后的工作簿字节。

    ``cached_bytes`` 是面板刚读过或刚写过的同一份工作簿。有它就不再向 VFS
    整本重读，连续拾取时少一次磁盘/对象库往返。
    """
    data = cached_bytes if cached_bytes is not None else vfs.read_file_bytes(workbook_node.id)
    table, saved = build_crossing_point_bytes(
        data,
        workbook_node.name,
        span_name,
        kind,
        point,
        prefs,
    )
    vfs.write_file_bytes(workbook_node.id, saved)
    return table, saved


def build_crossing_point_bytes(
    data: bytes,
    filename: str,
    span_name: str,
    kind: CrossingPointKind,
    point: XY,
    prefs: CrossingNetPrefs,
) -> tuple[CrossingPointsTable, bytes]:
    """
    只算出写入后的工作簿字节，不碰工作区。

    档号行已经在时只改坐标格；缺表或缺行时才整本写回。
    界面把这件事放进后台线程，写完再回主线程落盘。函数本身不依赖 Qt。
    """
    prefs = normalize_prefs(prefs)
    field_def = next(f for f in POINT_FIELDS if f.kind == kind)
    saved = try_write_existing_point_cells(data, span_name, field_def, point, prefs)
    if saved is None:
        saved = _rewrite_workbook_with_point(
            data,
            filename,
            span_name,
            field_def,
            point,
            prefs,
        )
    logger.info(
        "{} 写入点位 {} {}=({:.3f},{:.3f}) → {}",
        _LOG,
        span_name,
        field_def.label,
        point.x,
        point.y,
        filename,
    )
    table = read_points_from_bytes(saved, filename, span_name, prefs)
    written = table.points.get(kind)
    if written is None or abs(written.x - point.x) > _POINT_EPS or abs(written.y - point.y) > _POINT_EPS:
        raise RuntimeError(
            f"点位已写入「{filename}」，但回读「{span_name} / {field_def.label}」失败"
        )
    return table, saved


def _read_span_table(
    ws: Worksheet,
    cached_ws: Worksheet | None,
    span_name: str,
    prefs: CrossingNetPrefs,
) -> CrossingPointsTable:
    layout = resolve_sheet_layout(ws, prefs)
    span_key = normalize_header_text(prefs.span_column_header)
    span_col = layout.headers.get(span_key)
    if span_col is None:
        logger.warning("{} 表头缺少「{}」", _LOG, prefs.span_column_header)
        return CrossingPointsTable(span_name=span_name)

    row_idx = _first_row_with_data(
        [
            row
            for row, name in iter_span_rows(ws, layout, span_col, cached_ws)
            if name == normalize_span_name(span_name)
        ],
        lambda row: _workbook_row_has_point(ws, cached_ws, row, layout, prefs),
    )
    if row_idx is None:
        return CrossingPointsTable(span_name=span_name)

    points: dict[CrossingPointKind, XY] = {}
    for field_def in visible_point_fields(prefs):
        cx = layout.column(field_def.header_x)
        cy = layout.column(field_def.header_y)
        if cx is None or cy is None:
            continue
        x = _as_float(cell_display_value(ws, row_idx, cx, cached_ws))
        y = _as_float(cell_display_value(ws, row_idx, cy, cached_ws))
        if x is not None and y is not None:
            points[field_def.kind] = XY(x, y)

    scale_x = _as_float(
        cell_display_value(ws, row_idx, layout.column(prefs.scale_x_header), cached_ws)
        if layout.column(prefs.scale_x_header) is not None
        else None
    )
    scale_y = _as_float(
        cell_display_value(ws, row_idx, layout.column(prefs.scale_y_header), cached_ws)
        if layout.column(prefs.scale_y_header) is not None
        else None
    )
    rope_tensions = _read_rope_tensions(ws, row_idx, layout, cached_ws)
    sag_col = layout.column("弧垂")
    bearing_sag = (
        _as_float(cell_display_value(ws, row_idx, sag_col, cached_ws))
        if sag_col is not None
        else None
    )
    return CrossingPointsTable(
        span_name=span_name,
        points=points,
        rope_tensions=rope_tensions,
        scale_x=scale_x,
        scale_y=scale_y,
        bearing_sag=bearing_sag,
        row_1based=row_idx,
    )


def _ensure_sheet(wb: Workbook, prefs: CrossingNetPrefs) -> Worksheet:
    found = find_sheet_name(list(wb.sheetnames), prefs.workbook_sheet_name)
    if found is not None:
        return wb[found]
    return wb.create_sheet(prefs.workbook_sheet_name)


def _cached_sheet(wb: Workbook | None, prefs: CrossingNetPrefs) -> Worksheet | None:
    if wb is None:
        return None
    found = find_sheet_name(list(wb.sheetnames), prefs.workbook_sheet_name)
    if found is None:
        return None
    return wb[found]


def _header_map(ws: Worksheet) -> dict[str, int]:
    """兼容旧调用：按当前解析到的表头行生成列映射。"""
    from fx.features.crossing_net.domain.crossing_net import CrossingNetPrefs as _Prefs

    return resolve_sheet_layout(ws, _Prefs()).headers


def _ensure_headers(
    ws: Worksheet,
    prefs: CrossingNetPrefs,
    layout: CrossingSheetLayout | None = None,
) -> dict[str, int]:
    """确保必要表头存在（含自定索力列），返回规范化列映射。"""
    layout = layout or resolve_sheet_layout(ws, prefs)
    headers = dict(layout.headers)
    needed = [prefs.span_column_header, prefs.scale_x_header, prefs.scale_y_header]
    for field_def in visible_point_fields(prefs):
        needed.append(field_def.header_x)
        needed.append(field_def.header_y)
    needed.extend(ROPE_TENSION_HEADERS)
    next_col = max(headers.values(), default=0) + 1
    for name in needed:
        key = normalize_header_text(name)
        if key in headers:
            continue
        ws.cell(row=layout.header_row, column=next_col, value=name)
        headers[key] = next_col
        next_col += 1
    return headers


def _read_rope_tensions(
    ws: Worksheet,
    row_idx: int,
    layout: CrossingSheetLayout,
    cached_ws: Worksheet | None,
) -> list[RopeTensionValue]:
    """只读索力列；空值跳过。"""
    values: list[RopeTensionValue] = []
    for field_def in ROPE_TENSION_FIELDS:
        col = layout.column(field_def.header)
        if col is None:
            continue
        tons = _as_float(cell_display_value(ws, row_idx, col, cached_ws))
        if tons is None:
            continue
        values.append(RopeTensionValue(field=field_def, tons=tons))
    return values


def ensure_rope_tension_headers(
    vfs: VirtualFsService,
    workbook_node: NodeDTO,
    prefs: CrossingNetPrefs,
) -> list[str]:
    """若工作簿缺少索力表头则补齐并写回；返回本次新建的表头名。"""
    prefs = normalize_prefs(prefs)
    data = vfs.read_file_bytes(workbook_node.id)
    if _rope_headers_ready(data, workbook_node.name, prefs):
        return []
    wb = load_workbook(
        BytesIO(data),
        keep_vba=workbook_node.name.lower().endswith(".xlsm"),
    )
    created: list[str] = []
    try:
        ws = _ensure_sheet(wb, prefs)
        layout = resolve_sheet_layout(ws, prefs)
        before = set(layout.headers)
        _ensure_headers(ws, prefs, layout)
        after = resolve_sheet_layout(ws, prefs).headers
        created = [
            name
            for name in ROPE_TENSION_HEADERS
            if normalize_header_text(name) not in before
            and normalize_header_text(name) in after
        ]
        if created:
            out = BytesIO()
            wb.save(out)
            vfs.write_file_bytes(
                workbook_node.id,
                restore_untouched_formula_caches_after_openpyxl_save(data, out.getvalue()),
            )
            logger.info("{} 已补齐索力表头: {}", _LOG, "、".join(created))
    finally:
        wb.close()
    return created


def read_points_from_bytes(
    data: bytes,
    filename: str,
    span_name: str,
    prefs: CrossingNetPrefs,
) -> CrossingPointsTable:
    """读取一档点位。优先只解析点位表 XML，失败时再打开整本工作簿。"""
    workbook = CrossingWorkbookView(data)
    view = workbook.open_sheet(prefs.workbook_sheet_name)
    if view is not None:
        return _read_span_table_from_view(view, span_name, prefs)
    sheet_names = workbook.sheet_names()
    if sheet_names and find_sheet_name(sheet_names, prefs.workbook_sheet_name) is None:
        return CrossingPointsTable(span_name=span_name)
    wb, cached = _load_workbook_pair(data, filename, prefs, read_only=True)
    try:
        ws = _existing_sheet(wb, prefs)
        if ws is None:
            return CrossingPointsTable(span_name=span_name)
        cached_ws = _cached_sheet(cached, prefs) if cached is not None else None
        return _read_span_table(ws, cached_ws, span_name, prefs)
    finally:
        wb.close()
        if cached is not None:
            cached.close()


def _rewrite_workbook_with_point(
    data: bytes,
    filename: str,
    span_name: str,
    field_def: CrossingPointField,
    point: XY,
    prefs: CrossingNetPrefs,
) -> bytes:
    """用 openpyxl 补表、补列或补档号行后再写回。

    写入统一走可写库：样式、共享字符串、数据校验与公式链都由 openpyxl 维护，
    不手工解压改 XML。整本重写较慢，调用方应在后台线程里执行。
    """
    wb, cached = _load_workbook_pair(data, filename, prefs, read_only=False)
    try:
        ws = _ensure_sheet(wb, prefs)
        cached_ws = _cached_sheet(cached, prefs) if cached is not None else None
        layout = resolve_sheet_layout(ws, prefs)
        headers = _ensure_headers(ws, prefs, layout)
        layout = resolve_sheet_layout(ws, prefs)
        span_col = headers[normalize_header_text(prefs.span_column_header)]
        row_idx = _workbook_write_span_row(ws, layout, span_col, span_name, prefs, cached_ws)
        if row_idx is None:
            row_idx = next_append_row(ws, layout, span_col, cached_ws)
            ws.cell(row=row_idx, column=span_col, value=span_name)

        x_col = headers[normalize_header_text(field_def.header_x)]
        y_col = headers[normalize_header_text(field_def.header_y)]
        ws.cell(row=row_idx, column=x_col, value=float(point.x))
        ws.cell(row=row_idx, column=y_col, value=float(point.y))

        out = BytesIO()
        wb.save(out)
        saved = out.getvalue()
        if cached is not None:
            saved = restore_untouched_formula_caches_after_openpyxl_save(data, saved)
        return saved
    finally:
        wb.close()
        if cached is not None:
            cached.close()


def _rope_headers_ready(data: bytes, filename: str, prefs: CrossingNetPrefs) -> bool:
    """索力列表头已经齐时，打开面板不必再整本重写工作簿。"""
    view = CrossingWorkbookView(data).open_sheet(prefs.workbook_sheet_name)
    if view is not None:
        headers = view.layout(prefs).headers
        return all(normalize_header_text(name) in headers for name in ROPE_TENSION_HEADERS)
    wb, cached = _load_workbook_pair(data, filename, prefs, read_only=True)
    try:
        ws = _existing_sheet(wb, prefs)
        if ws is None:
            return False
        headers = resolve_sheet_layout(ws, prefs).headers
        return all(normalize_header_text(name) in headers for name in ROPE_TENSION_HEADERS)
    finally:
        wb.close()
        if cached is not None:
            cached.close()


def _load_workbook_pair(
    data: bytes,
    filename: str,
    prefs: CrossingNetPrefs | None = None,
    *,
    read_only: bool = False,
) -> tuple[Workbook, Workbook | None]:
    """打开公式簿。只有目标表里真有公式时，才再读一份缓存值簿。"""
    keep_vba = filename.lower().endswith(".xlsm")
    formula = load_workbook(
        BytesIO(data),
        data_only=False,
        keep_vba=keep_vba,
        read_only=read_only,
    )
    target = _existing_sheet(formula, prefs) if prefs is not None else None
    has_formula = _sheet_has_formula(target) if target is not None else _workbook_has_formula(formula)
    if not has_formula:
        return formula, None
    cached = load_workbook(BytesIO(data), data_only=True, read_only=read_only)
    return formula, cached


def _existing_sheet(wb: Workbook, prefs: CrossingNetPrefs | None) -> Worksheet | None:
    """按场景表名取已有工作表。"""
    if prefs is None:
        return None
    found = find_sheet_name(list(wb.sheetnames), prefs.workbook_sheet_name)
    if found is None:
        return None
    return wb[found]


def _sheet_has_formula(ws: Worksheet | None) -> bool:
    """这一张表里是否还有公式。"""
    if ws is None:
        return False
    for row in ws.iter_rows():
        for cell in row:
            value = cell.value
            if isinstance(value, str) and value.startswith("="):
                return True
    return False


def _workbook_has_formula(wb: Workbook) -> bool:
    """工作簿里是否还有公式。没有公式时不必再开一本 data_only。"""
    for ws in wb.worksheets:
        if _sheet_has_formula(ws):
            return True
    return False


def _read_span_table_from_view(
    view: CrossingSheetView,
    span_name: str,
    prefs: CrossingNetPrefs,
) -> CrossingPointsTable:
    """从点位表 XML 视图读取一档坐标、比例、索力和弧垂。"""
    layout = view.layout(prefs)
    span_col = layout.column(prefs.span_column_header)
    if span_col is None:
        logger.warning("{} 表头缺少「{}」", _LOG, prefs.span_column_header)
        return CrossingPointsTable(span_name=span_name)
    rows = view.find_span_rows(layout, span_col, span_name)
    if not rows:
        return CrossingPointsTable(span_name=span_name)
    row_idx = _first_row_with_data(rows, lambda row: _row_has_point(view, row, layout, prefs))
    if row_idx is None:
        # 同名行全都空着：当作没有这一档的点位，避免把空行当成有效数据。
        return CrossingPointsTable(span_name=span_name)

    points: dict[CrossingPointKind, XY] = {}
    for field_def in visible_point_fields(prefs):
        x_col = layout.column(field_def.header_x)
        y_col = layout.column(field_def.header_y)
        if x_col is None or y_col is None:
            continue
        if view.is_formula(row_idx, x_col) or view.is_formula(row_idx, y_col):
            continue
        x = _as_float(view.value(row_idx, x_col))
        y = _as_float(view.value(row_idx, y_col))
        if x is not None and y is not None:
            points[field_def.kind] = XY(x, y)

    scale_x_col = layout.column(prefs.scale_x_header)
    scale_y_col = layout.column(prefs.scale_y_header)
    rope_tensions: list[RopeTensionValue] = []
    for field_def in ROPE_TENSION_FIELDS:
        col = layout.column(field_def.header)
        if col is None:
            continue
        tons = _as_float(view.value(row_idx, col))
        if tons is None:
            continue
        rope_tensions.append(RopeTensionValue(field=field_def, tons=tons))
    sag_col = layout.column("弧垂")
    return CrossingPointsTable(
        span_name=span_name,
        points=points,
        rope_tensions=rope_tensions,
        scale_x=_as_float(view.value(row_idx, scale_x_col)) if scale_x_col is not None else None,
        scale_y=_as_float(view.value(row_idx, scale_y_col)) if scale_y_col is not None else None,
        bearing_sag=_as_float(view.value(row_idx, sag_col)) if sag_col is not None else None,
        row_1based=row_idx,
    )


def _workbook_row_has_point(
    ws: Worksheet,
    cached_ws: Worksheet | None,
    row: int,
    layout: CrossingSheetLayout,
    prefs: CrossingNetPrefs,
) -> bool:
    """openpyxl 路径：这一行是否有可用数据（点位、索力、比例或弧垂）。"""
    for field_def in visible_point_fields(prefs):
        cx = layout.column(field_def.header_x)
        cy = layout.column(field_def.header_y)
        if cx is None or cy is None:
            continue
        x = _as_float(cell_display_value(ws, row, cx, cached_ws))
        y = _as_float(cell_display_value(ws, row, cy, cached_ws))
        if x is not None and y is not None:
            return True
    for field_def in ROPE_TENSION_FIELDS:
        col = layout.column(field_def.header)
        if col is not None and _as_float(cell_display_value(ws, row, col, cached_ws)) is not None:
            return True
    for header in (prefs.scale_x_header, prefs.scale_y_header, "弧垂"):
        col = layout.column(header)
        if col is not None and _as_float(cell_display_value(ws, row, col, cached_ws)) is not None:
            return True
    return False


def _workbook_write_span_row(
    ws: Worksheet,
    layout: CrossingSheetLayout,
    span_col: int,
    span_name: str,
    prefs: CrossingNetPrefs,
    cached_ws: Worksheet | None,
) -> int | None:
    """
    整本写回时落到回读会用的那一行。

    同名档号有空行时，不能把新坐标写进空行，否则界面回读仍看到另一行的旧值。
    """
    from fx.features.crossing_net.infrastructure.sheet_layout import normalize_span_name

    target = normalize_span_name(span_name)
    rows = [row for row, name in iter_span_rows(ws, layout, span_col, cached_ws) if name == target]
    if not rows:
        return None
    data_row = _first_row_with_data(
        rows,
        lambda row: _workbook_row_has_point(ws, cached_ws, row, layout, prefs),
    )
    return data_row if data_row is not None else rows[0]


def _first_row_with_data(rows: list[int], has_data: Callable[[int], bool]) -> int | None:
    """
    同名档号占多行时，取第一个真正有数据的行。

    工作簿里偶尔出现同名档号占两行：一行有坐标、另一行空着。只认第一个匹配行的话，
    数据一旦挪到后面那行就会读成空值。按顺序找第一个有数据的行，两种填法都能读对。
    全都没有数据时返回 ``None``。
    """
    for row in rows:
        if has_data(row):
            return row
    return None


def _row_has_point(
    view: CrossingSheetView,
    row: int,
    layout: CrossingSheetLayout,
    prefs: CrossingNetPrefs,
) -> bool:
    """这一行是否有可用数据：至少一组完整点位，或有索力/比例/弧垂。"""
    for field_def in visible_point_fields(prefs):
        x_col = layout.column(field_def.header_x)
        y_col = layout.column(field_def.header_y)
        if x_col is None or y_col is None:
            continue
        if view.is_formula(row, x_col) or view.is_formula(row, y_col):
            continue
        x = _as_float(view.value(row, x_col))
        y = _as_float(view.value(row, y_col))
        if x is not None and y is not None:
            return True
    return _row_has_aux_data(view, row, layout, prefs)


def _row_has_aux_data(
    view: CrossingSheetView,
    row: int,
    layout: CrossingSheetLayout,
    prefs: CrossingNetPrefs,
) -> bool:
    """点位之外的数据：索力、图纸比例、弧垂。有这些也说明这一行是用户在用的。"""
    for field_def in ROPE_TENSION_FIELDS:
        col = layout.column(field_def.header)
        if col is not None and _as_float(view.value(row, col)) is not None:
            return True
    for header in (prefs.scale_x_header, prefs.scale_y_header, "弧垂"):
        col = layout.column(header)
        if col is not None and _as_float(view.value(row, col)) is not None:
            return True
    return False


def _as_float(value: Any) -> float | None:
    if value is None or value == "":
        return None
    if isinstance(value, str) and value.startswith("="):
        return None
    try:
        number = float(value)
    except (TypeError, ValueError):
        return None
    if number != number:  # NaN
        return None
    return number


__all__ = [
    "CrossingPointsTable",
    "build_crossing_point_bytes",
    "ensure_rope_tension_headers",
    "load_crossing_points",
    "read_points_from_bytes",
    "save_crossing_point",
    "save_crossing_point_bytes",
]
