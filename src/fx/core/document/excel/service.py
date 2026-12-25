"""表格加载/导出门面：格式判定、工作表名、按格式分派读取与 schema 推断。"""

from __future__ import annotations

from io import BytesIO
from loguru import logger
from pathlib import Path
from typing import Any
import json
import openpyxl
import pandas as pd

from fx.core.document.excel.reader import load_excel_sheet_for_display
from fx.core.document.excel.text import coerce_loaded_dataframe_to_strings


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
        try:
            from python_calamine import CalamineWorkbook

            book = CalamineWorkbook.from_filelike(BytesIO(data))
            try:
                return list(book.sheet_names)
            finally:
                book.close()
        except Exception as exc:  # noqa: BLE001
            logger.debug("calamine 读取工作表名失败，回退 openpyxl: {}", exc)
        wb = openpyxl.load_workbook(BytesIO(data), read_only=True)
        try:
            return list(wb.sheetnames)
        finally:
            wb.close()

    def column_names_from_bytes(
        self,
        data: bytes,
        *,
        name: str,
        sheet_name: str | None = None,
    ) -> list[str]:
        """
        只读取表头，不扫描数据行。

        创建引用目录时用来列出可选列。整表匹配会随着列数和文件夹数一起变慢，
        列名本身不需要把每一格都读出来。
        """
        ext = self.detect_format_from_name(name)
        if ext in {".xlsx", ".xlsm"}:
            frame = self.load_sheet_from_bytes(
                data,
                name=name,
                sheet_name=sheet_name,
                max_data_rows=0,
            )
        elif ext == ".csv":
            frame = pd.read_csv(BytesIO(data), encoding="utf-8-sig", nrows=0)
            frame.columns = [str(column) for column in frame.columns]
        elif ext == ".parquet":
            frame = pd.read_parquet(BytesIO(data), engine="pyarrow")
            frame = frame.iloc[:0]
        elif ext == ".json":
            frame = pd.read_json(BytesIO(data))
            frame = frame.iloc[:0]
        else:
            frame = self.load_sheet_from_bytes(data, name=name, sheet_name=sheet_name)
        return [text for column in frame.columns if (text := str(column).strip())]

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
            df = load_excel_sheet_for_display(raw, sheet_key)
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
        max_data_rows: int | None = None,
    ) -> pd.DataFrame:
        """
        从字节加载一张表。

        ``max_data_rows`` 只限制 Excel 数据行。预览用它先交出一屏，再读整表。
        """
        ext = self.detect_format_from_name(name, file_format_hint)
        if ext in {".xlsx", ".xlsm"}:
            sn: str | int = 0 if sheet_name is None else sheet_name
            if isinstance(sn, int):
                names = self.get_sheet_names_from_bytes(data, name=name)
                sheet_key = names[sn] if sn < len(names) else names[0]
            else:
                sheet_key = sn
            df = load_excel_sheet_for_display(data, sheet_key, max_data_rows=max_data_rows)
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
