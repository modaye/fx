"""
Excel 工作簿就地编辑：与 pandas Tab 对齐的 DataFrame 列、公式元数据、openpyxl 写回及 xlwings 重算。

表结构约定：默认识别第 1 行（1-based）为表头；若存在合并标题行则使用第 2 行。
数据自表头下一行起，与 :func:`pandas.read_excel` 及 :func:`fx.core.document.excel.header.detect_excel_header_row_0based` 一致。
"""

from __future__ import annotations

import math
import zipfile
from io import BytesIO
from pathlib import Path
from typing import Any
from xml.etree import ElementTree as ET

import openpyxl
import pandas as pd
from loguru import logger
from openpyxl.utils import get_column_letter

from fx.core.document.excel.text import (
    cell_value_to_display_string,
    coerce_loaded_dataframe_to_strings,
)

_EXCEL_DEBUG_MAX_SAMPLES = 24
_OOXML_NS = "http://schemas.openxmlformats.org/spreadsheetml/2006/main"
# 超大工作表跳过全表 ``isna`` / 公式缺省统计，避免加载阶段额外 O(行×列) 扫描。
_EXCEL_LOAD_SKIP_CELL_STATS_THRESHOLD = 400_000

ET.register_namespace("", _OOXML_NS)


def _excel_a1(c0: int, excel_row: int) -> str:
    """0-based 列下标 + 1-based 行号 → 如 ``B2``。"""
    return f"{get_column_letter(c0 + 1)}{excel_row}"


def _count_formula_cells(formula_grid: list[list[str | None]]) -> int:
    return sum(1 for row in formula_grid for c in row if c is not None)


def excel_column_indices_aligned_with_dataframe(ncols: int) -> list[int]:
    """
    将 DataFrame 列下标映射到工作表物理列（0-based）。

    在加载阶段**不再剔除** Excel 中标记为隐藏的列时，``pandas.read_excel`` 与工作表从左到右的
    列顺序一致，因此第 ``j`` 列 DataFrame 对应工作表第 ``j`` 列（0-based）。
    """
    return list(range(ncols))


def read_formula_grid_for_sheet(
    data: bytes,
    sheet_name: str,
    *,
    nrows: int,
    ncols: int,
    visible_excel_cols_0based: list[int],
    first_data_row_1based: int = 2,
) -> list[list[str | None]]:
    """
    读取与当前 DataFrame 对齐的公式网格：有公式则为 ``=...`` 字符串，否则为 ``None``。
    """
    bio = BytesIO(data)
    wb = openpyxl.load_workbook(bio, data_only=False, keep_vba=True)
    try:
        ws = wb[sheet_name]
        grid: list[list[str | None]] = []
        for i in range(nrows):
            row_f: list[str | None] = []
            excel_row = first_data_row_1based + i
            for j in range(ncols):
                if j >= len(visible_excel_cols_0based):
                    row_f.append(None)
                    continue
                c0 = visible_excel_cols_0based[j]
                cell = ws.cell(row=excel_row, column=c0 + 1)
                v = cell.value
                if cell.data_type == "f" and isinstance(v, str) and v.startswith("="):
                    row_f.append(v)
                else:
                    row_f.append(None)
            grid.append(row_f)
        return grid
    finally:
        wb.close()
        bio.close()


def _is_missing_excel_cached_display(val: Any) -> bool:
    """openpyxl / pandas 单元格值是否视为「无可用展示值」。"""
    if val is None:
        return True
    if isinstance(val, str) and val.strip() == "":
        return True
    try:
        return bool(pd.isna(val))
    except (TypeError, ValueError):
        return False


def _formula_positions_still_missing(df: pd.DataFrame, formula_grid: list[list[str | None]]) -> int:
    n = 0
    for i in range(len(df)):
        for j in range(len(df.columns)):
            if i < len(formula_grid) and j < len(formula_grid[i]) and formula_grid[i][j] is not None:
                if _is_missing_excel_cached_display(df.iat[i, j]):
                    n += 1
    return n


def merge_data_only_cached_values_into_dataframe(
    df: pd.DataFrame,
    data: bytes,
    sheet_name: str,
    visible_excel_cols_0based: list[int],
    formula_grid: list[list[str | None]],
    *,
    first_data_row_1based: int = 2,
) -> pd.DataFrame:
    """
    用 ``data_only=True``、``read_only=False`` 再读一遍工作簿，把单元格中**已保存的公式缓存结果**
    写回 ``DataFrame``。

    ``visible_excel_cols_0based[j]`` 为 DataFrame 第 ``j`` 列对应的工作表物理列下标（0-based），
    与 :func:`read_formula_grid_for_sheet` 使用同一映射。

    ``pandas.read_excel``（openpyxl 引擎在 ``read_only=True`` 下）对部分由 Excel 保存的公式格会读成
    NaN，而本机用 Excel 打开能看到值；此处与 :func:`read_formula_grid_for_sheet` 的行列映射一致，
    专门补足展示用的缓存值。编辑时仍由模型 ``EditRole`` + ``formula_grid`` 显示 ``=...``。
    """
    bio = BytesIO(data)
    wb = openpyxl.load_workbook(bio, data_only=True, read_only=False)
    filled_formula = 0
    missing_cache_formula = 0
    filled_plain = 0
    problem_lines: list[str] = []
    try:
        ws = wb[sheet_name]
        out = coerce_loaded_dataframe_to_strings(df.copy())
        nrows, ncols = len(out), len(out.columns)
        for i in range(nrows):
            excel_row = first_data_row_1based + i
            for j in range(ncols):
                if j >= len(visible_excel_cols_0based):
                    continue
                c0 = visible_excel_cols_0based[j]
                cell = ws.cell(row=excel_row, column=c0 + 1)
                cached = cell.value
                has_formula = (
                    i < len(formula_grid)
                    and j < len(formula_grid[i])
                    and formula_grid[i][j] is not None
                )
                if has_formula:
                    if not _is_missing_excel_cached_display(cached):
                        out.iat[i, j] = cell_value_to_display_string(cached)
                        filled_formula += 1
                    else:
                        missing_cache_formula += 1
                        if len(problem_lines) < _EXCEL_DEBUG_MAX_SAMPLES:
                            addr = _excel_a1(c0, excel_row)
                            prev = out.iat[i, j]
                            ftxt = formula_grid[i][j]
                            fshort = (ftxt[:72] + "…") if isinstance(ftxt, str) and len(ftxt) > 72 else ftxt
                            problem_lines.append(
                                f"  {addr} 公式={fshort!r} pandas格值={prev!r} "
                                f"data_only缓存={cached!r} openpyxl数据类型={cell.data_type!r}",
                            )
                        cur = out.iat[i, j]
                        if _is_missing_excel_cached_display(cur) or (
                            isinstance(cur, str) and cur.strip().startswith("=")
                        ):
                            # openpyxl 保存公式后不会生成计算缓存；先显示公式文本，等待用户用 Excel 重算刷新结果。
                            out.iat[i, j] = formula_grid[i][j]
                else:
                    cur = out.iat[i, j]
                    if _is_missing_excel_cached_display(cur) and not _is_missing_excel_cached_display(
                        cached,
                    ):
                        out.iat[i, j] = cell_value_to_display_string(cached)
                        filled_plain += 1
        still_empty = _formula_positions_still_missing(out, formula_grid)
        logger.info(
            "[excel] merge_cached sheet={!r} | 公式格从XML缓存写入={} | 公式格仍无缓存={} | "
            "常数格用缓存补缺={} | 合并后公式位仍空白={}",
            sheet_name,
            filled_formula,
            missing_cache_formula,
            filled_plain,
            still_empty,
        )
        if problem_lines:
            logger.warning(
                "[excel] 下列公式格在 data_only 下无缓存（文件里缺 <v> 或未保存计算结果时与 Excel 不同步）；"
                "最多 {} 条样本：\n{}",
                len(problem_lines),
                "\n".join(problem_lines),
            )
        logger.debug(
            "[excel] merge_cached 详情 first_col_mapping df列0.. → Excel列(1-based)= {}",
            [visible_excel_cols_0based[k] + 1 for k in range(min(ncols, len(visible_excel_cols_0based)))],
        )
        return out
    finally:
        wb.close()
        bio.close()


def _python_value_for_openpyxl(val: Any) -> Any:
    if val is None:
        return None
    if isinstance(val, float) and math.isnan(val):
        return None
    if hasattr(val, "item") and callable(val.item):
        try:
            return val.item()
        except Exception:  # noqa: BLE001
            return val
    return val


def _restore_formula_caches_in_sheet_xml(
    original_xml: bytes,
    saved_xml: bytes,
) -> bytes:
    """
    将 ``saved_xml`` 中未直接编辑的公式格缓存 ``<v>`` 恢复为 ``original_xml`` 的旧值。

    ``openpyxl`` 在 ``wb.save()`` 后会清掉公式缓存；这里仅恢复未直接编辑公式格的旧缓存，
    以便 UI 后续可继续显示“上次计算结果”，并由上层决定是否标记为“可能过时”。
    """
    ns = {"x": _OOXML_NS}
    original_root = ET.fromstring(original_xml)
    saved_root = ET.fromstring(saved_xml)

    original_cache: dict[str, tuple[str, str | None]] = {}
    for cell in original_root.findall(".//x:c", ns):
        ref = cell.attrib.get("r")
        if not ref:
            continue
        if cell.find("x:f", ns) is None:
            continue
        value_el = cell.find("x:v", ns)
        if value_el is not None and value_el.text is not None:
            original_cache[ref] = (value_el.text, cell.attrib.get("t"))

    if not original_cache:
        return saved_xml

    for cell in saved_root.findall(".//x:c", ns):
        ref = cell.attrib.get("r")
        if not ref:
            continue
        if cell.find("x:f", ns) is None:
            continue
        if ref not in original_cache:
            continue
        cached_value, cached_type = original_cache[ref]
        value_el = cell.find("x:v", ns)
        if value_el is None:
            value_el = ET.SubElement(cell, f"{{{_OOXML_NS}}}v")
        value_el.text = cached_value
        if cached_type is not None:
            cell.attrib["t"] = cached_type
        else:
            cell.attrib.pop("t", None)

    return ET.tostring(saved_root, encoding="utf-8", xml_declaration=True)


def restore_untouched_formula_caches_after_openpyxl_save(
    original_bytes: bytes,
    saved_bytes: bytes,
) -> bytes:
    """恢复 ``openpyxl`` 保存后被清空的未改动公式缓存值。

    这是 Excel 保存契约的公开入口。业务模块不得再导入以下划线开头的内部函数。
    """
    return _restore_untouched_formula_caches_after_openpyxl_save(original_bytes, saved_bytes)


def _restore_untouched_formula_caches_after_openpyxl_save(
    original_bytes: bytes,
    saved_bytes: bytes,
) -> bytes:
    """恢复 ``openpyxl`` 保存后被清空的未改动公式缓存值。"""
    zin_orig = zipfile.ZipFile(BytesIO(original_bytes), "r")
    try:
        zin_saved = zipfile.ZipFile(BytesIO(saved_bytes), "r")
        try:
            out = BytesIO()
            with zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED) as zout:
                for info in zin_saved.infolist():
                    raw = zin_saved.read(info.filename)
                    if info.filename.startswith("xl/worksheets/") and info.filename.endswith(".xml"):
                        try:
                            original_raw = zin_orig.read(info.filename)
                        except KeyError:
                            original_raw = raw
                        raw = _restore_formula_caches_in_sheet_xml(
                            original_raw,
                            raw,
                        )
                    zout.writestr(info, raw)
            return out.getvalue()
        finally:
            zin_saved.close()
    finally:
        zin_orig.close()


def apply_sheet_patch_edits_to_workbook_bytes(
    xlsx_bytes: bytes,
    sheet_name: str,
    df: pd.DataFrame,
    formula_grid: list[list[str | None]],
    visible_excel_cols_0based: list[int],
    dirty_cells: set[tuple[int, int]],
    *,
    keep_vba: bool = True,
    first_data_row_1based: int = 2,
) -> bytes:
    """
    仅将脏单元格写回工作簿，并恢复未改动公式格的旧缓存值。

    说明：
        ``openpyxl`` 保存后会清掉整个工作簿的公式缓存；为了让未改动公式格继续显示
        “上次计算结果”，这里在保存后把原始工作簿中未改动公式格的 ``<v>`` 恢复回来。
    """
    if not dirty_cells:
        return xlsx_bytes

    bio = BytesIO(xlsx_bytes)
    wb = openpyxl.load_workbook(bio, keep_vba=keep_vba)
    try:
        if sheet_name not in wb.sheetnames:
            msg = f"工作表不存在: {sheet_name}"
            raise ValueError(msg)
        ws = wb[sheet_name]
        for i, j in sorted(dirty_cells):
            if i < 0 or j < 0 or j >= len(visible_excel_cols_0based):
                continue
            if i >= len(df):
                continue
            excel_row = first_data_row_1based + i
            c0 = visible_excel_cols_0based[j]
            cell = ws.cell(row=excel_row, column=c0 + 1)
            f_cell: str | None = None
            if i < len(formula_grid) and j < len(formula_grid[i]):
                f_cell = formula_grid[i][j]
            if f_cell and str(f_cell).strip().startswith("="):
                cell.value = str(f_cell).strip()
            else:
                cell.value = _python_value_for_openpyxl(df.iat[i, j])
        out = BytesIO()
        wb.save(out)
        saved_bytes = out.getvalue()
        return _restore_untouched_formula_caches_after_openpyxl_save(xlsx_bytes, saved_bytes)
    finally:
        wb.close()


def apply_sheet_edits_to_workbook_bytes(
    xlsx_bytes: bytes,
    sheet_name: str,
    df: pd.DataFrame,
    formula_grid: list[list[str | None]],
    visible_excel_cols_0based: list[int],
    *,
    keep_vba: bool = True,
    first_data_row_1based: int = 2,
) -> bytes:
    """
    将当前表页的 DataFrame 与公式网格写回内存中的工作簿字节，其它工作表与样式尽可能保留。

    ``formula_grid`` 与 ``df`` 形状须一致；若某格为 ``=`` 开头的公式字符串，则写入公式，否则写入 ``df`` 中的常量值。
    """
    dirty_cells = {
        (i, j)
        for i in range(len(df))
        for j in range(min(len(df.columns), len(visible_excel_cols_0based)))
    }
    return apply_sheet_patch_edits_to_workbook_bytes(
        xlsx_bytes,
        sheet_name,
        df,
        formula_grid,
        visible_excel_cols_0based,
        dirty_cells,
        keep_vba=keep_vba,
        first_data_row_1based=first_data_row_1based,
    )


def recalculate_excel_workbook_with_xlwings(path: Path) -> None:
    """
    使用本机 Microsoft Excel 打开路径对应工作簿、全量重算并保存。

    Requires:
        已安装 Excel 与 ``xlwings``；仅适用于 Windows（或已配置 xlwings 的环境）。

    Raises:
        RuntimeError: 未安装 xlwings 或 Excel 自动化失败时。
    """
    path = path.resolve()
    if not path.is_file():
        msg = f"找不到工作簿: {path}"
        raise FileNotFoundError(msg)
    try:
        import xlwings as xw
    except ImportError as e:
        msg = "未安装 xlwings，无法调用 Excel 重算。请安装：uv add xlwings"
        raise RuntimeError(msg) from e

    app = xw.App(visible=False, add_book=False)
    try:
        wb = app.books.open(str(path))
        try:
            wb.app.calculate()
            wb.save()
        finally:
            wb.close()
    finally:
        app.quit()


def load_sheet_display_and_formula_state(
    data: bytes,
    *,
    sheet_name: str,
    name: str,
    file_format_hint: str | None = None,
) -> tuple[pd.DataFrame, list[list[str | None]], list[int]]:
    """
    加载当前工作表：``SpreadsheetService``（``pd.read_excel``，保留含 Excel 标记隐藏在内的全部列）得到表格骨架，再
    :func:`merge_data_only_cached_values_into_dataframe` 用文件中公式**缓存结果**填满 pandas 未读出的
    公式格；**公式字符串**仅用于编辑/写回，由 :func:`read_formula_grid_for_sheet` 单独加载。

    返回的第三项为 DataFrame 列下标到工作表物理列（0-based）的映射，用于写回与公式网格对齐。
    """
    from fx.core.document.excel.header import detect_excel_header_layout
    from fx.core.document.excel.service import SpreadsheetService

    ss = SpreadsheetService()
    df = ss.load_sheet_from_bytes(
        data,
        name=name,
        sheet_name=sheet_name,
        file_format_hint=file_format_hint,
    )
    nrows, ncols = len(df), len(df.columns)
    if ncols == 0:
        return df, [[] for _ in range(nrows)], []
    layout = detect_excel_header_layout(data, sheet_name)
    first_data_row_1based = layout.first_data_row_1based
    cell_budget = nrows * ncols
    skip_cell_stats = cell_budget > _EXCEL_LOAD_SKIP_CELL_STATS_THRESHOLD
    vis = excel_column_indices_aligned_with_dataframe(ncols)
    formulas = read_formula_grid_for_sheet(
        data,
        sheet_name,
        nrows=nrows,
        ncols=ncols,
        visible_excel_cols_0based=vis,
        first_data_row_1based=first_data_row_1based,
    )
    n_formula = _count_formula_cells(formulas)
    if skip_cell_stats:
        logger.info(
            "[excel] load_sheet file={!r} sheet={!r} shape={}×{} pandas_na_cells=<skipped large sheet> "
            "formula_cells_detected={} df_to_excel_col_0based=<{} cols>",
            name,
            sheet_name,
            nrows,
            ncols,
            n_formula,
            ncols,
        )
    else:
        df_na_total = int(df.isna().sum().sum())
        logger.info(
            "[excel] load_sheet file={!r} sheet={!r} shape={}×{} pandas_na_cells={} formula_cells_detected={} "
            "df_to_excel_col_0based={}",
            name,
            sheet_name,
            nrows,
            ncols,
            df_na_total,
            n_formula,
            vis,
        )
    df_before_merge_na_formula = (
        -1 if skip_cell_stats else _formula_positions_still_missing(df, formulas)
    )
    df = merge_data_only_cached_values_into_dataframe(
        df, data, sheet_name, vis, formulas, first_data_row_1based=first_data_row_1based
    )
    df = coerce_loaded_dataframe_to_strings(df)
    after_na_formula = (
        -1 if skip_cell_stats else _formula_positions_still_missing(df, formulas)
    )
    logger.info(
        "[excel] load_sheet done file={!r} sheet={!r} formula位点pandas缺值={} → 合并后仍缺={}",
        name,
        sheet_name,
        df_before_merge_na_formula,
        after_na_formula,
    )
    # ``DataFrameTableModel.set_dataframe`` 会对公式网格再做 ``deepcopy``；此处不再复制一份以降低峰值内存与耗时。
    return df, formulas, vis


__all__ = [
    "apply_sheet_edits_to_workbook_bytes",
    "apply_sheet_patch_edits_to_workbook_bytes",
    "excel_column_indices_aligned_with_dataframe",
    "load_sheet_display_and_formula_state",
    "merge_data_only_cached_values_into_dataframe",
    "read_formula_grid_for_sheet",
    "recalculate_excel_workbook_with_xlwings",
    "restore_untouched_formula_caches_after_openpyxl_save",
]
