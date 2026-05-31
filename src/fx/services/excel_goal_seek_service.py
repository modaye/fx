"""
Excel 单变量求解：表头解析、列定位与 xlwings 调用本机 Goal Seek。
"""

from __future__ import annotations

from collections.abc import Callable
from io import BytesIO
from pathlib import Path

from loguru import logger
from openpyxl import load_workbook
from openpyxl.utils import get_column_letter

from fx.domain.goal_seek import GoalSeekPreset, MatchedGoalSeek, match_presets_to_headers


def list_sheet_header_names_from_bytes(data: bytes, sheet_name: str) -> list[str]:
    """
    读取工作表第 1 行全部非空表头（含隐藏列），用于与全局正则规则匹配。

    与数据预览 Tab 是否隐藏列无关，保证与 Excel 中 Goal Seek 列一致。
    """
    bio = BytesIO(data)
    wb = load_workbook(bio, read_only=True, data_only=True)
    try:
        if sheet_name not in wb.sheetnames:
            msg = f"工作表不存在: {sheet_name}"
            raise ValueError(msg)
        ws = wb[sheet_name]
        row = next(ws.iter_rows(min_row=1, max_row=1, values_only=True), ())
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

    Returns:
        ``goal_col``, ``var_col``, ``start_row``, ``end_row``（均为 1-based 行号语境下的列字母与行号）。
    """
    bio = BytesIO(path.read_bytes())
    wb = load_workbook(bio, read_only=True, data_only=True)
    try:
        ws = wb[sheet_name]
        row = next(ws.iter_rows(min_row=1, max_row=1, values_only=True), ())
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


def run_goal_seek_on_workbook(
    path: Path,
    sheet_name: str,
    *,
    goal_col: str,
    var_col: str,
    start_row: int,
    end_row: int,
    goal_value: float,
    progress: Callable[[int, int, str], None] | None = None,
    cancel_check: Callable[[], bool] | None = None,
) -> tuple[int, int]:
    """
    对本机 Excel 工作簿指定列逐行执行 Goal Seek。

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

    total = max(0, end_row - start_row + 1)
    ok_count = 0
    fail_count = 0
    app = xw.App(visible=False, add_book=False)
    app.display_alerts = False
    app.screen_updating = False
    try:
        wb = app.books.open(str(path), update_links=False)
        try:
            sheet = wb.sheets[sheet_name]
            for row in range(start_row, end_row + 1):
                if cancel_check and cancel_check():
                    break
                goal_cell = f"{goal_col}{row}"
                var_cell = f"{var_col}{row}"
                cur = row - start_row + 1
                if progress:
                    progress(cur, total, f"{sheet_name}!{var_cell}")
                try:
                    sheet.range(goal_cell).api.GoalSeek(
                        goal_value,
                        sheet.range(var_cell).api,
                    )
                    ok_count += 1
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
            wb.close()
    finally:
        app.quit()
    return ok_count, fail_count


def run_matched_goal_seek(
    path: Path,
    sheet_name: str,
    matched: MatchedGoalSeek,
    *,
    progress: Callable[[int, int, str], None] | None = None,
    cancel_check: Callable[[], bool] | None = None,
) -> tuple[int, int]:
    """对一条匹配规则解析列范围并执行 Goal Seek。"""
    goal_col, var_col, start_row, end_row = resolve_goal_seek_range(
        path,
        sheet_name,
        matched.goal_header,
        matched.var_header,
    )
    return run_goal_seek_on_workbook(
        path,
        sheet_name,
        goal_col=goal_col,
        var_col=var_col,
        start_row=start_row,
        end_row=end_row,
        goal_value=matched.preset.goal_value,
        progress=progress,
        cancel_check=cancel_check,
    )


__all__ = [
    "list_sheet_header_names_from_bytes",
    "match_presets_on_sheet",
    "resolve_goal_seek_range",
    "run_goal_seek_on_workbook",
    "run_matched_goal_seek",
]
