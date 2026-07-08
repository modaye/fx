"""pandas 表格加载与导出（自 py-tplx ``spreadsheet_service`` 迁移，去仓库依赖）。"""

from __future__ import annotations

import hashlib
import json
import math
import zipfile
from dataclasses import dataclass
from io import BytesIO
from pathlib import Path
from typing import Any
from xml.etree import ElementTree as ET

import openpyxl
import pandas as pd
from loguru import logger


def _strip_ooxml_local_tag(tag: str) -> str:
    """去掉 Clark 记法命名空间前缀，便于与本地标签名比较。"""
    return tag.rpartition("}")[2] if "}" in tag else tag


def _xl_relationship_target_to_zip_member(target: str) -> str:
    """将 workbook.rels 中的 ``Target`` 转为 zip 内路径（如 ``xl/worksheets/sheet1.xml``）。"""
    t = target.replace("\\", "/").strip()
    if t.startswith("/xl/"):
        return t.lstrip("/")
    if t.startswith("xl/"):
        return t
    return "xl/" + t.lstrip("/")


def _parse_hidden_cols_from_worksheet_xml(xml_bytes: bytes) -> set[int]:
    """
    从单个 worksheet 部件解析 ``hidden`` 列，生成 0 基列下标集合。

    OOXML ``col`` 的 ``min`` / ``max`` 为 1-based 闭区间列号。
    """
    hidden: set[int] = set()
    try:
        root = ET.fromstring(xml_bytes)
    except ET.ParseError:
        return hidden
    for el in root.iter():
        if _strip_ooxml_local_tag(el.tag) != "col":
            continue
        if el.get("hidden") not in ("1", "true", "True"):
            continue
        try:
            mn = int(el.get("min", "1"))
            mx = int(el.get("max", el.get("min", "1")))
        except ValueError:
            continue
        for c in range(mn, mx + 1):
            hidden.add(c - 1)
    return hidden


def _resolve_worksheet_zip_member(zf: zipfile.ZipFile, sheet_name: str | int) -> str | None:
    """
    根据工作表名或 0 基下标，解析 ``xl/worksheets/sheetN.xml`` 在 zip 内的路径。

    仅映射 ``Relationship`` 类型为 worksheet 的项；解析失败返回 ``None``（由调用方回退 openpyxl）。
    """
    try:
        wb_root = ET.fromstring(zf.read("xl/workbook.xml"))
    except (KeyError, ET.ParseError, OSError):
        return None

    sheet_entries: list[tuple[str, str]] = []
    for el in wb_root.iter():
        if _strip_ooxml_local_tag(el.tag) != "sheet":
            continue
        name = el.get("name")
        rid = None
        for ak, av in el.attrib.items():
            if ak.endswith("}id"):
                rid = av
                break
        if name is None or rid is None:
            continue
        sheet_entries.append((str(name), rid))

    if not sheet_entries:
        return None

    if isinstance(sheet_name, int):
        if sheet_name < 0 or sheet_name >= len(sheet_entries):
            return None
        chosen_rid = sheet_entries[sheet_name][1]
    else:
        chosen_rid = None
        target_name = str(sheet_name)
        for nm, r in sheet_entries:
            if nm == target_name:
                chosen_rid = r
                break
        if chosen_rid is None:
            return None

    try:
        rel_root = ET.fromstring(zf.read("xl/_rels/workbook.xml.rels"))
    except (KeyError, ET.ParseError, OSError):
        return None

    rid_to_target: dict[str, str] = {}
    for rel in rel_root.iter():
        if _strip_ooxml_local_tag(rel.tag) != "Relationship":
            continue
        rid = rel.get("Id")
        target = rel.get("Target")
        typ = rel.get("Type", "")
        if rid and target and typ.endswith("/worksheet"):
            rid_to_target[rid] = target

    target = rid_to_target.get(chosen_rid)
    if not target:
        return None

    member = _xl_relationship_target_to_zip_member(target)
    try:
        zf.getinfo(member)
    except KeyError:
        return None
    return member


def _excel_hidden_column_0based_indexes_ooxml_zip(data: bytes, sheet_name: str | int) -> set[int] | None:
    """
    仅从 OOXML zip 扫描隐藏列，避免第二次完整 ``openpyxl.load_workbook``。

    Returns:
        解析成功（含「无隐藏列」的空集）时返回 ``set``；无法从 zip 解析时返回 ``None`` ，由调用方回退。
    """
    try:
        zf = zipfile.ZipFile(BytesIO(data), "r")
    except zipfile.BadZipFile:
        return None
    try:
        member = _resolve_worksheet_zip_member(zf, sheet_name)
        if member is None:
            return None
        try:
            xml_bytes = zf.read(member)
        except KeyError:
            return None
        return _parse_hidden_cols_from_worksheet_xml(xml_bytes)
    finally:
        zf.close()


def _read_excel_sheet_bytes_calamine_or_openpyxl(
    data: bytes,
    sheet_name: str | int,
    *,
    header_row_0based: int = 0,
) -> pd.DataFrame:
    """优先 ``python-calamine``（Rust），失败则回退 ``openpyxl``（单表头行，兼容旧调用）。"""
    layout = ExcelHeaderLayout(
        header_rows_0based=(header_row_0based,),
        flat_column_names=(),
    )
    return _read_excel_sheet_bytes_with_layout(data, sheet_name, layout)


@dataclass(frozen=True, slots=True)
class ExcelHeaderLayout:
    """工作表表头区域：可含多行合并标题 + 末行列名。"""

    header_rows_0based: tuple[int, ...]
    flat_column_names: tuple[str, ...]

    @property
    def last_header_row_0based(self) -> int:
        return self.header_rows_0based[-1]

    @property
    def first_data_row_1based(self) -> int:
        return self.last_header_row_0based + 2


def _excel_cell_display(ws: openpyxl.worksheet.worksheet.Worksheet, row_1based: int, col_1based: int) -> str:
    """读取单元格展示文本；合并格取合并区域左上角值。"""
    for merged in ws.merged_cells.ranges:
        if (
            merged.min_row <= row_1based <= merged.max_row
            and merged.min_col <= col_1based <= merged.max_col
        ):
            v = ws.cell(merged.min_row, merged.min_col).value
            return "" if v is None else str(v).strip()
    v = ws.cell(row_1based, col_1based).value
    return "" if v is None else str(v).strip()


def _excel_merged_value_grid(
    ws: openpyxl.worksheet.worksheet.Worksheet,
    *,
    nrows: int,
    ncols: int,
) -> list[list[str]]:
    """构建含合并格填充值的前 ``nrows`` 行网格（0-based 行下标）。"""
    grid: list[list[str]] = []
    for r in range(1, nrows + 1):
        grid.append([_excel_cell_display(ws, r, c) for c in range(1, ncols + 1)])
    return grid


def _row_nonempty_count(row: list[str]) -> int:
    return sum(1 for v in row if v.strip())


def _row_distinct_nonempty_values(row: list[str]) -> int:
    """一行中非空单元格的去重文本个数。"""
    return len({v.strip() for v in row if v.strip()})


def _row_looks_like_sparse_title_row(row: list[str]) -> bool:
    """
    是否像「标题/副标题」行（整行合并后通常只有 1 种可见文案）。

    与「列名行」区分：列名行往往有多个不同列名，即使存在横向分组合并。
    """
    return _row_distinct_nonempty_values(row) <= 1


def _row_in_vertical_merge_from_first_row(
    ws: openpyxl.worksheet.worksheet.Worksheet,
    row_1based: int,
) -> bool:
    """
    行是否落在**自第 1 行向下**的垂直合并区域内（常见跨行大标题）。

    openpyxl ``merged_cells`` 行列下标均为 **1-based**，与 Excel 一致；此处 ``row_1based`` 亦 1-based。
    """
    return any(
        m.min_row == 1
        and m.max_row > m.min_row
        and m.min_row <= row_1based <= m.max_row
        for m in ws.merged_cells.ranges
    )


def _row_has_horizontal_merge(ws: openpyxl.worksheet.worksheet.Worksheet, row_1based: int) -> bool:
    """该行是否存在仅横向跨列的合并（``min_row == max_row`` 且跨多列）。"""
    return any(
        m.min_row == m.max_row == row_1based and m.max_col > m.min_col
        for m in ws.merged_cells.ranges
    )


def _merge_suggests_header_row(
    ws: openpyxl.worksheet.worksheet.Worksheet,
    row_1based: int,
    grid_row: list[str],
) -> bool:
    """
    合并格是否暗示当前行仍属表头区。

    - **第 1 行**：存在自第 1 行起的纵向合并或横向跨列合并 → 视为标题行（允许角标/单位等造成多个不同文案）。
    - **第 2 行**：横向合并且整行像副标题（稀疏单行文案）→ 副标题行。
    - **第 3 行及以后**：不再因合并延伸表头（避免数据区合并误判）。
    """
    if row_1based == 1:
        if _row_in_vertical_merge_from_first_row(ws, 1):
            return True
        if _row_has_horizontal_merge(ws, 1):
            return True
        return False
    if row_1based == 2 and _row_has_horizontal_merge(ws, 2):
        return _row_looks_like_sparse_title_row(grid_row)
    return False


def _should_continue_header_block(
    ws: openpyxl.worksheet.worksheet.Worksheet,
    row_index_0based: int,
    grid: list[list[str]],
    nonempty_counts: list[int],
) -> bool:
    """
    根据第 ``row_index_0based`` 行与下一行关系，判断是否仍将下一行算入表头。

    ``grid`` 下标 0 对应 Excel 第 1 行；与 openpyxl 1-based 通过 ``+1`` 对齐，无额外偏移。
    """
    if row_index_0based >= len(nonempty_counts) - 1:
        return False
    r1 = row_index_0based + 1
    cur_row = grid[row_index_0based]
    cur = nonempty_counts[row_index_0based]
    nxt = nonempty_counts[row_index_0based + 1]
    if _merge_suggests_header_row(ws, r1, cur_row):
        return True
    # 当前行极稀疏、下一行出现多列内容 → 常见「标题 + 列名」阶梯
    if cur <= 1 and nxt >= 2:
        return True
    # 第 1 行 → 第 2 行：标题行常比列名行更空，允许密度阶梯
    if row_index_0based == 0 and cur < nxt and nxt >= 2:
        return True
    # 更下方：仅稀疏标题行可凭密度阶梯延续
    if cur < nxt and nxt >= 2 and _row_looks_like_sparse_title_row(cur_row):
        return True
    return False


def _flatten_excel_header_column_names(header_grid: list[list[str]]) -> list[str]:
    """将多行表头（含合并格已展开）合并为单列名，如 ``年度 / 部门 / 数量``。"""
    if not header_grid:
        return []
    ncols = len(header_grid[0])
    names: list[str] = []
    for c in range(ncols):
        parts: list[str] = []
        for row in header_grid:
            if c >= len(row):
                continue
            text = row[c].strip()
            if not text:
                continue
            if not parts or parts[-1] != text:
                parts.append(text)
        names.append(" / ".join(parts) if parts else f"列{c + 1}")
    return names


def _trim_trailing_empty_excel_columns(grid: list[list[str]]) -> list[list[str]]:
    """去掉右侧全空的列，避免 pandas 读出多余 ``Unnamed`` 列。"""
    if not grid:
        return grid
    ncols = len(grid[0])
    last = ncols
    while last > 0:
        if any(row[last - 1].strip() for row in grid if last - 1 < len(row)):
            break
        last -= 1
    if last == ncols:
        return grid
    return [row[:last] for row in grid]


# 同一工作簿字节 + 工作表名在一次预览流程中会被加载与 Goal Seek 等多处查询；缓存避免重复 openpyxl 解析。
_excel_header_layout_cache: dict[tuple[str, str], ExcelHeaderLayout] = {}
_EXCEL_HEADER_LAYOUT_CACHE_MAX = 64


def clear_excel_header_layout_cache() -> None:
    """工作簿字节变更后可选清空表头布局缓存（同内容哈希未变时通常不必调用）。"""
    _excel_header_layout_cache.clear()


def _excel_header_layout_cache_key(data: bytes, sheet_name: str) -> tuple[str, str]:
    return (hashlib.sha256(data).hexdigest(), sheet_name)


def _detect_excel_header_layout_uncached(
    data: bytes,
    sheet_name: str,
    *,
    max_scan_rows: int = 15,
) -> ExcelHeaderLayout:
    """执行一次 openpyxl 表头扫描（无缓存）。"""
    bio = BytesIO(data)
    wb = openpyxl.load_workbook(bio, read_only=False, data_only=True)
    try:
        if sheet_name not in wb.sheetnames:
            return ExcelHeaderLayout(header_rows_0based=(0,), flat_column_names=())
        ws = wb[sheet_name]
        total_rows = ws.max_row or 1
        total_cols = ws.max_column or 1
        if total_rows < 1:
            return ExcelHeaderLayout(header_rows_0based=(0,), flat_column_names=())
        scan_rows = min(total_rows, max_scan_rows)
        scan_cols = min(total_cols, 256)
        grid = _excel_merged_value_grid(ws, nrows=scan_rows, ncols=scan_cols)
        grid = _trim_trailing_empty_excel_columns(grid)
        if not grid:
            return ExcelHeaderLayout(header_rows_0based=(0,), flat_column_names=())
        nonempty = [_row_nonempty_count(row) for row in grid]
        header_end = 0
        for i in range(len(grid) - 1):
            if _should_continue_header_block(ws, i, grid, nonempty):
                header_end = i
                continue
            header_end = i
            break
        header_rows = tuple(range(0, header_end + 1))
        header_grid = grid[: header_end + 1]
        flat_names = tuple(_flatten_excel_header_column_names(header_grid))
        if len(header_rows) > 1 or _merge_suggests_header_row(ws, 1, grid[0]):
            logger.debug(
                "[excel] 表头布局 sheet={!r} excel_header_rows_1based={} n_header_rows={} "
                "first_data_row_1based={} flat_columns={}",
                sheet_name,
                [h + 1 for h in header_rows],
                len(header_rows),
                header_rows[-1] + 2,
                list(flat_names)[:8],
            )
        return ExcelHeaderLayout(header_rows_0based=header_rows, flat_column_names=flat_names)
    finally:
        wb.close()
        bio.close()


def detect_excel_header_layout(data: bytes, sheet_name: str, *, max_scan_rows: int = 15) -> ExcelHeaderLayout:
    """
    检测表头区域：支持多行合并标题 + 末行列名，并生成展平列名。

    数据区以 ``header=None`` + ``skiprows`` 读取，列名使用合并后的 ``flat_column_names``。
    相同 ``data`` 与 ``sheet_name`` 在一次会话内命中内存缓存，避免预览加载与 Goal Seek 重复解析。
    """
    key = _excel_header_layout_cache_key(data, sheet_name)
    cached = _excel_header_layout_cache.get(key)
    if cached is not None:
        return cached
    layout = _detect_excel_header_layout_uncached(data, sheet_name, max_scan_rows=max_scan_rows)
    if len(_excel_header_layout_cache) >= _EXCEL_HEADER_LAYOUT_CACHE_MAX:
        _excel_header_layout_cache.clear()
    _excel_header_layout_cache[key] = layout
    return layout


def detect_excel_header_row_0based(data: bytes, sheet_name: str) -> int:
    """末列表头行（0-based）；供 Goal Seek 等读取列名字符串。"""
    return detect_excel_header_layout(data, sheet_name).last_header_row_0based


def excel_first_data_row_1based(header_row_0based: int) -> int:
    """表头行（0-based）之下第一条数据行在 Excel 中的 1-based 行号。"""
    return header_row_0based + 2


def _read_excel_sheet_bytes_with_layout(
    data: bytes,
    sheet_name: str | int,
    layout: ExcelHeaderLayout,
) -> pd.DataFrame:
    """按表头布局跳过标题行，并套用展平后的列名。"""
    skip = len(layout.header_rows_0based)
    bio = BytesIO(data)
    try:
        df = pd.read_excel(
            bio,
            sheet_name=sheet_name,
            engine="calamine",
            dtype=str,
            header=None,
            skiprows=skip,
        )
    except Exception as e:  # noqa: BLE001
        logger.debug("Excel calamine 读取失败，回退 openpyxl: {}", e)
        bio.seek(0)
        df = pd.read_excel(
            bio,
            sheet_name=sheet_name,
            engine="openpyxl",
            dtype=str,
            header=None,
            skiprows=skip,
        )
    if not isinstance(df, pd.DataFrame):
        msg = "无法将工作表读为二维表"
        raise ValueError(msg)
    if layout.flat_column_names:
        names = list(layout.flat_column_names)
        if len(names) < len(df.columns):
            names.extend(f"列{i + 1}" for i in range(len(names), len(df.columns)))
        df.columns = names[: len(df.columns)]
    else:
        df.columns = [str(c) for c in df.columns]
    # 去掉仍可能出现的 Unnamed 尾列（空列）
    drop_cols = [
        c
        for c in df.columns
        if str(c).startswith("Unnamed:") and df[c].map(lambda x: str(x).strip() == "").all()
    ]
    if drop_cols:
        df = df.drop(columns=drop_cols)
    return df


def excel_hidden_column_0based_indexes_workbook(
    workbook: openpyxl.Workbook,
    sheet_name: str | int,
) -> set[int]:
    """工作簿内指定表隐藏列的 0 基下标集合。"""
    hidden: set[int] = set()
    try:
        if isinstance(sheet_name, int):
            if sheet_name < 0 or sheet_name >= len(workbook.sheetnames):
                return set()
            name = workbook.sheetnames[sheet_name]
        else:
            name = str(sheet_name)
        worksheet = workbook[name]
        for dimension in worksheet.column_dimensions.values():
            if not getattr(dimension, "hidden", False):
                continue
            start = max(int(getattr(dimension, "min", 1) or 1) - 1, 0)
            end = int(getattr(dimension, "max", start + 1) or (start + 1))
            hidden.update(range(start, end))
    except Exception:  # noqa: BLE001
        return set()
    return hidden


def excel_hidden_column_0based_indexes_path(
    file_path: Path | str,
    sheet_name: str | int,
) -> set[int]:
    """优先 OOXML 轻量解析；与 :func:`excel_hidden_column_0based_indexes_bytes` 一致。"""
    try:
        data = Path(file_path).read_bytes()
    except OSError:
        return set()
    return excel_hidden_column_0based_indexes_bytes(data, sheet_name)


def excel_hidden_column_0based_indexes_bytes(
    data: bytes,
    sheet_name: str | int,
) -> set[int]:
    """
    隐藏列下标：先解析 zip 内 ``sheet.xml`` 的 ``cols/col[@hidden]``，失败再 ``openpyxl`` 全量加载。

    与旧实现相比，常见 xlsx 预览路径不再对同一文件做第二次完整工作簿解析。
    """
    fast = _excel_hidden_column_0based_indexes_ooxml_zip(data, sheet_name)
    if fast is not None:
        return fast
    workbook = None
    try:
        workbook = openpyxl.load_workbook(BytesIO(data), read_only=False, data_only=True)
        return excel_hidden_column_0based_indexes_workbook(workbook, sheet_name)
    except Exception:  # noqa: BLE001
        return set()
    finally:
        if workbook is not None:
            workbook.close()


def drop_hidden_excel_columns(
    df: pd.DataFrame,
    file_path: Path | str,
    sheet_name: str | int,
) -> pd.DataFrame:
    hidden = excel_hidden_column_0based_indexes_path(file_path, sheet_name)
    if not hidden or len(df.columns) == 0:
        return df
    visible = [i for i in range(len(df.columns)) if i not in hidden]
    if not visible:
        return df.iloc[:, []]
    return df.iloc[:, visible]


def cell_value_to_display_string(value: Any) -> str:
    """
    将单元格标量转为展示/模板用字符串；空值与 pandas 缺失统一为空串。

    长整型身份证号、前导零文本等若被 Excel 存为文本，openpyxl 读为 ``str``，
    若与 pandas 推断的 ``int64`` 列混写会报错；加载后统一转字符串可避免该问题。
    """
    if value is None:
        return ""
    if isinstance(value, str):
        return value
    if isinstance(value, bool):
        return "TRUE" if value else "FALSE"
    if isinstance(value, float) and math.isnan(value):
        return ""
    try:
        if pd.isna(value):
            return ""
    except (TypeError, ValueError):
        pass
    return str(value)


def coerce_loaded_dataframe_to_strings(df: pd.DataFrame) -> pd.DataFrame:
    """
    将整张表（含各列）转为 ``object``  dtype 下的 Python ``str``，避免数字列与文本格冲突。

    表头列名亦规范为 ``str``。空单元格为 ``\"\"``。

    Excel 加载后与合并公式缓存值（见 ``excel_workbook_editor.merge_data_only_cached_values_into_dataframe``）
    均依赖 ``object`` 列可安全写入展示字符串。
    """
    if df.empty:
        out = df.copy()
        out.columns = [str(c) for c in out.columns]
        return out
    out = df.copy()
    for c in df.columns:
        out[c] = out[c].map(cell_value_to_display_string).astype(object)
    out.columns = [str(c) for c in out.columns]
    return out


def drop_hidden_excel_columns_bytes(
    df: pd.DataFrame,
    xlsx_bytes: bytes,
    sheet_name: str | int,
) -> pd.DataFrame:
    hidden = excel_hidden_column_0based_indexes_bytes(xlsx_bytes, sheet_name)
    if not hidden or len(df.columns) == 0:
        return df
    visible = [i for i in range(len(df.columns)) if i not in hidden]
    if not visible:
        return df.iloc[:, []]
    return df.iloc[:, visible]


class SpreadsheetService:
    """加载/保存表格数据，供数据导入 Tab 与对话框使用（无 DataSource 仓储）。"""

    _FORMAT_HINTS = {
        "xlsx": ".xlsx",
        ".xlsx": ".xlsx",
        "xlsm": ".xlsm",
        ".xlsm": ".xlsm",
        "excel": ".xlsx",
        "csv": ".csv",
        ".csv": ".csv",
        "json": ".json",
        ".json": ".json",
        "parquet": ".parquet",
        ".parquet": ".parquet",
    }

    def _normalize_format_hint(self, file_format_hint: str | None) -> str:
        if not file_format_hint:
            return ""
        return self._FORMAT_HINTS.get(file_format_hint.lower(), "")

    def detect_format(self, file_path: Path, file_format_hint: str | None = None) -> str:
        normalized_hint = self._normalize_format_hint(file_format_hint)
        if normalized_hint:
            return normalized_hint

        ext = file_path.suffix.lower()
        if ext in {".xlsx", ".xlsm", ".csv", ".json", ".parquet"}:
            return ext

        try:
            with open(file_path, "rb") as handle:
                prefix = handle.read(4)
        except OSError:
            return ext

        if prefix == b"PAR1":
            return ".parquet"
        if prefix.startswith(b"PK"):
            return ".xlsx"
        return ext

    def detect_format_from_name(self, name: str, file_format_hint: str | None = None) -> str:
        if file_format_hint:
            h = self._normalize_format_hint(file_format_hint)
            if h:
                return h
        lower = name.lower()
        for ext in (".xlsx", ".xlsm", ".csv", ".json", ".parquet"):
            if lower.endswith(ext):
                return ext
        return ""

    def get_sheet_names(
        self,
        file_path: Path,
        file_format_hint: str | None = None,
    ) -> list[str]:
        ext = self.detect_format(file_path, file_format_hint)
        if ext in {".xlsx", ".xlsm"}:
            wb = openpyxl.load_workbook(str(file_path), read_only=True)
            try:
                return list(wb.sheetnames)
            finally:
                wb.close()
        return [file_path.stem if file_path.suffix else file_path.name]

    def get_sheet_names_from_bytes(self, data: bytes, *, name: str) -> list[str]:
        """从内存中的工作簿字节解析工作表名（非 xlsx 则退化为单「表」）。"""
        ext = self.detect_format_from_name(name)
        if ext not in {".xlsx", ".xlsm"}:
            stem = Path(name).stem if name else "data"
            return [stem or "data"]
        wb = openpyxl.load_workbook(BytesIO(data), read_only=True)
        try:
            return list(wb.sheetnames)
        finally:
            wb.close()

    def load_sheet(
        self,
        file_path: Path,
        sheet_name: str | None = None,
        file_format_hint: str | None = None,
    ) -> pd.DataFrame:
        ext = self.detect_format(file_path, file_format_hint)
        if ext in {".xlsx", ".xlsm"}:
            sn: str | int = 0 if sheet_name is None else sheet_name
            if isinstance(sn, int):
                names = self.get_sheet_names(file_path, file_format_hint)
                sheet_key = names[sn] if sn < len(names) else names[0]
            else:
                sheet_key = sn
            raw = Path(file_path).read_bytes()
            layout = detect_excel_header_layout(raw, sheet_key)
            try:
                df = _read_excel_sheet_bytes_with_layout(raw, sn, layout)
            except Exception:  # noqa: BLE001
                bio = BytesIO(raw)
                df = pd.read_excel(
                    bio,
                    sheet_name=sn,
                    engine="openpyxl",
                    dtype=str,
                    header=None,
                    skiprows=len(layout.header_rows_0based),
                )
                if layout.flat_column_names:
                    names = list(layout.flat_column_names)
                    if len(names) < len(df.columns):
                        names.extend(f"列{i + 1}" for i in range(len(names), len(df.columns)))
                    df.columns = names[: len(df.columns)]
            if not isinstance(df, pd.DataFrame):
                msg = "无法将工作表读为二维表"
                raise ValueError(msg)
        elif ext == ".parquet":
            df = pd.read_parquet(str(file_path), engine="pyarrow", dtype=str)
        elif ext == ".csv":
            df = pd.read_csv(str(file_path), encoding="utf-8-sig", dtype=str)
        elif ext == ".json":
            df = pd.read_json(str(file_path), dtype=str)
        else:
            df = pd.read_excel(
                str(file_path),
                sheet_name=sheet_name or 0,
                engine="openpyxl",
                dtype=str,
            )
        df.columns = [str(c) for c in df.columns]
        return coerce_loaded_dataframe_to_strings(df)

    def load_sheet_from_bytes(
        self,
        data: bytes,
        *,
        name: str,
        sheet_name: str | None = None,
        file_format_hint: str | None = None,
    ) -> pd.DataFrame:
        ext = self.detect_format_from_name(name, file_format_hint)
        if ext in {".xlsx", ".xlsm"}:
            sn: str | int = 0 if sheet_name is None else sheet_name
            if isinstance(sn, int):
                names = self.get_sheet_names_from_bytes(data, name=name)
                sheet_key = names[sn] if sn < len(names) else names[0]
            else:
                sheet_key = sn
            layout = detect_excel_header_layout(data, sheet_key)
            df = _read_excel_sheet_bytes_with_layout(data, sn, layout)
        elif ext == ".parquet":
            df = pd.read_parquet(BytesIO(data), engine="pyarrow", dtype=str)
        elif ext == ".csv":
            df = pd.read_csv(BytesIO(data), encoding="utf-8-sig", dtype=str)
        elif ext == ".json":
            df = pd.read_json(BytesIO(data), dtype=str)
        else:
            msg = f"不支持的格式: {ext or name}"
            raise ValueError(msg)
        df.columns = [str(c) for c in df.columns]
        return coerce_loaded_dataframe_to_strings(df)

    def dataframe_to_parquet_bytes(self, df: pd.DataFrame) -> bytes:
        buf = BytesIO()
        df.to_parquet(buf, engine="pyarrow", index=False)
        return buf.getvalue()

    def dataframe_to_csv_bytes(self, df: pd.DataFrame) -> bytes:
        return df.to_csv(index=False, encoding="utf-8-sig").encode("utf-8-sig")

    def infer_schema(self, df: pd.DataFrame) -> list[dict[str, Any]]:
        schema = []
        for i, col in enumerate(df.columns):
            dtype = str(df[col].dtype)
            if "int" in dtype or "float" in dtype:
                col_type = "number"
            elif "datetime" in dtype:
                col_type = "date"
            elif "bool" in dtype:
                col_type = "boolean"
            else:
                col_type = "text"
            schema.append({"col_name": col, "col_type": col_type, "col_index": i})
        return schema

    def schema_json(self, df: pd.DataFrame) -> str:
        return json.dumps(self.infer_schema(df), ensure_ascii=False)


__all__ = [
    "SpreadsheetService",
    "ExcelHeaderLayout",
    "cell_value_to_display_string",
    "coerce_loaded_dataframe_to_strings",
    "clear_excel_header_layout_cache",
    "detect_excel_header_layout",
    "detect_excel_header_row_0based",
    "drop_hidden_excel_columns",
    "drop_hidden_excel_columns_bytes",
    "excel_first_data_row_1based",
    "excel_hidden_column_0based_indexes_path",
    "excel_hidden_column_0based_indexes_bytes",
]
