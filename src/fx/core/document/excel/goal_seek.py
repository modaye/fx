"""
Excel 单变量求解：表头解析、列定位与 xlwings 调用本机 Goal Seek。
"""

from __future__ import annotations

from collections.abc import Callable, Iterable, Sequence
from io import BytesIO
from pathlib import Path

from loguru import logger
from openpyxl import load_workbook
from openpyxl.utils import get_column_letter

from fx.domain.goal_seek import (
    GoalSeekCellRole,
    GoalSeekPreset,
    MatchedGoalSeek,
    match_presets_to_headers,
)
from fx.core.document.excel.header import detect_excel_header_layout


def model_row_indices_to_excel_rows(
    model_rows: Iterable[int],
    *,
    first_data_row_1based: int = 2,
) -> list[int]:
    """
    将数据表 Tab 中 0-based 行号转为 Excel 1-based 行号。

    预览模型第 ``n`` 行对应工作表第 ``n + first_data_row_1based`` 行（表头行之上一行为标题行时该值为 3）。
    """
    out: list[int] = []
    seen: set[int] = set()
    for raw in model_rows:
        if raw < 0:
            continue
        excel_row = int(raw) + first_data_row_1based
        if excel_row not in seen:
            seen.add(excel_row)
            out.append(excel_row)
    out.sort()
    return out


def list_sheet_header_names_from_bytes(data: bytes, sheet_name: str) -> list[str]:
    """
    读取工作表列名列表（含合并标题展平结果），用于与全局正则规则匹配。

    优先使用 :func:`detect_excel_header_layout` 的 ``flat_column_names``，与数据预览 Tab 列名一致。
    """
    layout = detect_excel_header_layout(data, sheet_name)
    if layout.flat_column_names:
        return [str(n).strip() for n in layout.flat_column_names if str(n).strip()]
    header_row_1based = layout.last_header_row_0based + 1
    bio = BytesIO(data)
    wb = load_workbook(bio, read_only=True, data_only=True)
    try:
        if sheet_name not in wb.sheetnames:
            msg = f"工作表不存在: {sheet_name}"
            raise ValueError(msg)
        ws = wb[sheet_name]
        row = next(ws.iter_rows(min_row=header_row_1based, max_row=header_row_1based, values_only=True), ())
        headers: list[str] = []
        for cell in row:
            if cell is None:
                continue
            text = str(cell).strip()
            if text:
                headers.append(text)
        return headers
    finally:
        wb.close()
        bio.close()


def match_presets_on_sheet(
    data: bytes,
    sheet_name: str,
    presets: list[GoalSeekPreset],
) -> list[MatchedGoalSeek]:
    """结合工作簿字节与预设列表，返回当前表可执行的匹配项。"""
    headers = list_sheet_header_names_from_bytes(data, sheet_name)
    return match_presets_to_headers(headers, presets)


def _goal_seek_succeeded(com_result: object) -> bool:
    """解释 Excel ``Range.GoalSeek`` 的返回值（True / -1 表示成功）。"""
    if com_result is True:
        return True
    if com_result is False or com_result is None:
        return False
    try:
        return int(com_result) != 0  # type: ignore[arg-type]
    except (TypeError, ValueError):
        return bool(com_result)


def resolve_goal_seek_range(
    path: Path,
    sheet_name: str,
    goal_header: str,
    var_header: str,
    *,
    start_row: int = 2,
) -> tuple[str, str, int, int]:
    """
    解析公式列/变量列字母与末行号。

    列定位优先使用与预览一致的 ``flat_column_names`` 下标（支持多行合并表头），
    避免用「末行原始单元格文本」查找展平列名导致列错位或误判成功。

    Returns:
        ``goal_col``, ``var_col``, ``start_row``, ``end_row``（均为 1-based 行号语境下的列字母与行号）。
    """
    bio = BytesIO(path.read_bytes())
    data = bio.getvalue()
    layout = detect_excel_header_layout(data, sheet_name)
    header_row_1based = layout.last_header_row_0based + 1
    first_data_row = layout.first_data_row_1based
    if start_row == 2:
        start_row = first_data_row

    flat_names = [str(n).strip() for n in layout.flat_column_names]
    goal_col: str | None = None
    var_col: str | None = None
    if flat_names:
        if goal_header not in flat_names or var_header not in flat_names:
            msg = f"表头不存在: {goal_header!r} / {var_header!r}"
            raise ValueError(msg)
        goal_col = get_column_letter(flat_names.index(goal_header) + 1)
        var_col = get_column_letter(flat_names.index(var_header) + 1)

    bio.seek(0)
    wb = load_workbook(bio, read_only=True, data_only=False)
    try:
        if sheet_name not in wb.sheetnames:
            msg = f"工作表不存在: {sheet_name}"
            raise ValueError(msg)
        ws = wb[sheet_name]
        if goal_col is None or var_col is None:
            row = next(
                ws.iter_rows(min_row=header_row_1based, max_row=header_row_1based, values_only=True),
                (),
            )
            header_map: dict[str, int] = {}
            for i, c in enumerate(row, start=1):
                if c is None:
                    continue
                text = str(c).strip()
                if text:
                    header_map[text] = i
            if goal_header not in header_map or var_header not in header_map:
                msg = f"表头不存在: {goal_header!r} / {var_header!r}"
                raise ValueError(msg)
            goal_col = get_column_letter(header_map[goal_header])
            var_col = get_column_letter(header_map[var_header])
        end_row = ws.max_row or start_row
        if end_row < start_row:
            end_row = start_row
        return goal_col, var_col, start_row, end_row
    finally:
        wb.close()
        bio.close()


def inspect_goal_seek_cell_roles(
    path: Path,
    sheet_name: str,
    *,
    goal_col: str,
    var_col: str,
    sample_row: int,
) -> GoalSeekCellRole:
    """
    检查「公式列 / 变量列」是否指向了正确角色的单元格。

    Excel 的 Goal Seek 要求目标单元格是公式、可变单元格是常量。规则填反时 Excel 会抛
    「引用无效」，调用方只能看到每行都失败，因此这里先读出两列的真实单元格类型，
    好把「规则填反」和「真的不收敛」区分开。

    Args:
        path: 工作簿路径。
        sheet_name: 工作表名。
        goal_col: 公式列字母（用户配置的「公式列表头」落到的列）。
        var_col: 变量列字母（用户配置的「变量列表头」落到的列）。
        sample_row: 用来判定角色的样例行（通常取第一条待求解行）。

    Returns:
        :class:`GoalSeekCellRole`；读取失败时按「无法判定」处理，不打断求解。
    """
    goal_is_formula = True
    var_is_formula = False
    bio = BytesIO(path.read_bytes())
    try:
        wb = load_workbook(bio, read_only=True, data_only=False)
        try:
            if sheet_name not in wb.sheetnames:
                return GoalSeekCellRole(True, False, goal_col, var_col)
            ws = wb[sheet_name]
            goal_value = ws[f"{goal_col}{sample_row}"].value
            var_value = ws[f"{var_col}{sample_row}"].value
        finally:
            wb.close()
    except Exception:  # noqa: BLE001
        logger.warning("[goal_seek] 单元格角色检查失败，按可执行继续: {}", path)
        return GoalSeekCellRole(True, False, goal_col, var_col)

    goal_is_formula = _cell_looks_like_formula(goal_value)
    var_is_formula = _cell_looks_like_formula(var_value)
    return GoalSeekCellRole(
        goal_is_formula=goal_is_formula,
        var_is_formula=var_is_formula,
        goal_sample=f"{goal_col}{sample_row} {_cell_preview(goal_value)}",
        var_sample=f"{var_col}{sample_row} {_cell_preview(var_value)}",
    )


def _cell_looks_like_formula(value: object) -> bool:
    """单元格内容是否是公式（openpyxl 以 ``=`` 开头的字符串返回公式原文）。"""
    return isinstance(value, str) and value.startswith("=")


def _cell_preview(value: object, limit: int = 40) -> str:
    """把单元格内容压成一句可读摘要，供报错回显。"""
    if value is None:
        return "（空）"
    text = str(value).strip()
    if not text:
        return "（空）"
    return text if len(text) <= limit else f"{text[:limit]}…"


def run_goal_seek_on_workbook(
    path: Path,
    sheet_name: str,
    *,
    goal_col: str,
    var_col: str,
    start_row: int,
    end_row: int,
    goal_value: float,
    excel_rows: Sequence[int] | None = None,
    progress: Callable[[int, int, str], None] | None = None,
    cancel_check: Callable[[], bool] | None = None,
) -> tuple[int, int]:
    """
    对本机 Excel 工作簿指定列逐行执行 Goal Seek。

    ``excel_rows`` 若给定，则**仅**对这些 1-based 行号求解（用于数据表 Tab 勾选行）；
    否则对 ``[start_row, end_row]`` 连续区间逐行求解。

    Returns:
        ``(成功行数, 失败行数)``
    """
    path = path.resolve()
    if not path.is_file():
        msg = f"找不到工作簿: {path}"
        raise FileNotFoundError(msg)

    try:
        import xlwings as xw
    except ImportError as e:
        msg = "未安装 xlwings，无法调用 Excel 单变量求解。请安装：uv add xlwings"
        raise RuntimeError(msg) from e

    if excel_rows is not None:
        # 勾选行已映射为 Excel 行号；再按当前表的数据起始行过滤，避免写到表头行
        rows_to_run = sorted({int(r) for r in excel_rows if int(r) >= start_row})
    else:
        rows_to_run = list(range(start_row, end_row + 1))
    if not rows_to_run:
        msg = (
            "没有可求解的数据行：勾选行可能落在表头区域，或行号映射与表头布局不一致。"
            f"（数据起始行={start_row}）"
        )
        raise ValueError(msg)

    total = len(rows_to_run)
    ok_count = 0
    fail_count = 0

    wb = None
    created_app = None
    close_book = False
    path_key = str(path.resolve())

    # 优先复用已在 Excel 中打开的同一工作簿，避免写临时副本导致「界面显示成功、外部文件未变」
    try:
        for running_app in list(xw.apps):
            for book in list(running_app.books):
                try:
                    if str(Path(book.fullname).resolve()) == path_key:
                        wb = book
                        break
                except Exception:  # noqa: BLE001
                    continue
            if wb is not None:
                break
    except Exception:  # noqa: BLE001
        wb = None

    if wb is None:
        created_app = xw.App(visible=False, add_book=False)
        created_app.display_alerts = False
        created_app.screen_updating = False
        wb = created_app.books.open(str(path), update_links=False)
        close_book = True

    try:
        sheet = wb.sheets[sheet_name]
        for cur, row in enumerate(rows_to_run, start=1):
            if cancel_check and cancel_check():
                break
            goal_cell = f"{goal_col}{row}"
            var_cell = f"{var_col}{row}"
            if progress:
                progress(cur, total, f"{sheet_name}!{var_cell}")
            try:
                com_result = sheet.range(goal_cell).api.GoalSeek(
                    goal_value,
                    sheet.range(var_cell).api,
                )
                if _goal_seek_succeeded(com_result):
                    ok_count += 1
                else:
                    fail_count += 1
                    logger.warning(
                        "[goal_seek] 行 {} 未收敛 {}!{} → {}",
                        row,
                        sheet_name,
                        goal_cell,
                        var_cell,
                    )
            except Exception as e:  # noqa: BLE001
                fail_count += 1
                logger.warning(
                    "[goal_seek] 行 {} 失败 {}!{}: {}",
                    row,
                    sheet_name,
                    goal_cell,
                    e,
                )
        wb.save()
    finally:
        if close_book and wb is not None:
            try:
                wb.close()
            except Exception:  # noqa: BLE001
                pass
        if created_app is not None:
            try:
                created_app.quit()
            except Exception:  # noqa: BLE001
                pass
    return ok_count, fail_count


def run_matched_goal_seek(
    path: Path,
    sheet_name: str,
    matched: MatchedGoalSeek,
    *,
    excel_rows: Sequence[int] | None = None,
    progress: Callable[[int, int, str], None] | None = None,
    cancel_check: Callable[[], bool] | None = None,
) -> tuple[int, int]:
    """
    对一条匹配规则解析列范围并执行 Goal Seek。

    执行前先体检两列角色：目标单元格必须是公式、可变单元格必须是常量。
    规则填反（把变量列当公式列）时直接抛出带修改指引的 ``ValueError``，
    避免 Excel 逐行抛「引用无效」后只留下「全部失败」的笼统结果。
    """
    goal_col, var_col, start_row, end_row = resolve_goal_seek_range(
        path,
        sheet_name,
        matched.goal_header,
        matched.var_header,
    )
    sample_row = min(excel_rows) if excel_rows else start_row
    role = inspect_goal_seek_cell_roles(
        path,
        sheet_name,
        goal_col=goal_col,
        var_col=var_col,
        sample_row=sample_row,
    )
    problem = role.problem_text()
    if problem is not None:
        logger.warning(
            "[goal_seek] 规则角色不匹配 sheet={!r} goal={} var={} goal_is_formula={} var_is_formula={}",
            sheet_name,
            matched.goal_header,
            matched.var_header,
            role.goal_is_formula,
            role.var_is_formula,
        )
        raise ValueError(problem)
    logger.info(
        "[goal_seek] 列定位 sheet={!r} goal={}{} var={}{} rows={}..{} excel_rows={}",
        sheet_name,
        goal_col,
        start_row,
        var_col,
        start_row,
        start_row,
        end_row,
        list(excel_rows) if excel_rows is not None else None,
    )
    return run_goal_seek_on_workbook(
        path,
        sheet_name,
        goal_col=goal_col,
        var_col=var_col,
        start_row=start_row,
        end_row=end_row,
        goal_value=matched.preset.goal_value,
        excel_rows=excel_rows,
        progress=progress,
        cancel_check=cancel_check,
    )


__all__ = [
    "GoalSeekCellRole",
    "inspect_goal_seek_cell_roles",
    "list_sheet_header_names_from_bytes",
    "match_presets_on_sheet",
    "model_row_indices_to_excel_rows",
    "resolve_goal_seek_range",
    "run_goal_seek_on_workbook",
    "run_matched_goal_seek",
]
