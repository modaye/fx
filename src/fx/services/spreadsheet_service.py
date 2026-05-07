"""pandas 表格加载与导出（自 py-tplx ``spreadsheet_service`` 迁移，去仓库依赖）。"""

from __future__ import annotations

import json
import math
from io import BytesIO
from pathlib import Path
from typing import Any

import openpyxl
import pandas as pd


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
    path = Path(file_path)
    workbook = None
    try:
        workbook = openpyxl.load_workbook(str(path), read_only=False, data_only=True)
        return excel_hidden_column_0based_indexes_workbook(workbook, sheet_name)
    except Exception:  # noqa: BLE001
        return set()
    finally:
        if workbook is not None:
            workbook.close()


def excel_hidden_column_0based_indexes_bytes(
    data: bytes,
    sheet_name: str | int,
) -> set[int]:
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
    """
    if df.empty:
        out = df.copy()
        out.columns = [str(c) for c in out.columns]
        return out
    blocks: dict[Any, pd.Series] = {}
    for c in df.columns:
        blocks[c] = df[c].map(cell_value_to_display_string).astype(object)
    out = pd.DataFrame(blocks, index=df.index)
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
            df = pd.read_excel(str(file_path), sheet_name=sn, engine="openpyxl", dtype=str)
            df = drop_hidden_excel_columns(df, file_path, sn)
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
            raw = pd.read_excel(BytesIO(data), sheet_name=sn, engine="openpyxl", dtype=str)
            if not isinstance(raw, pd.DataFrame):
                msg = "无法将工作表读为二维表"
                raise ValueError(msg)
            df = drop_hidden_excel_columns_bytes(raw, data, sn)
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
    "cell_value_to_display_string",
    "coerce_loaded_dataframe_to_strings",
    "drop_hidden_excel_columns",
    "drop_hidden_excel_columns_bytes",
    "excel_hidden_column_0based_indexes_path",
    "excel_hidden_column_0based_indexes_bytes",
]
