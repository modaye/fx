"""pandas 表格加载与导出（自 py-tplx ``spreadsheet_service`` 迁移，去仓库依赖）。"""

from __future__ import annotations

import json
import math
import zipfile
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
) -> pd.DataFrame:
    """优先 ``python-calamine``（Rust），失败则回退 ``openpyxl``。"""
    bio = BytesIO(data)
    try:
        df = pd.read_excel(bio, sheet_name=sheet_name, engine="calamine", dtype=str)
    except Exception as e:  # noqa: BLE001
        logger.debug("Excel calamine 读取失败，回退 openpyxl: {}", e)
        bio.seek(0)
        df = pd.read_excel(bio, sheet_name=sheet_name, engine="openpyxl", dtype=str)
    if not isinstance(df, pd.DataFrame):
        msg = "无法将工作表读为二维表"
        raise ValueError(msg)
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
            try:
                df = pd.read_excel(str(file_path), sheet_name=sn, engine="calamine", dtype=str)
            except Exception:  # noqa: BLE001
                df = pd.read_excel(str(file_path), sheet_name=sn, engine="openpyxl", dtype=str)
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
            df = _read_excel_sheet_bytes_calamine_or_openpyxl(data, sn)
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
