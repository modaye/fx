"""Excel 隐藏列：从工作簿解析列下标，并据此裁剪 DataFrame。"""

from __future__ import annotations

from io import BytesIO
from pathlib import Path
from xml.etree import ElementTree as ET
import openpyxl
import pandas as pd
import zipfile

from fx.core.document.excel.ooxml import resolve_worksheet_zip_member, strip_ooxml_local_tag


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
        if strip_ooxml_local_tag(el.tag) != "col":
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
        member = resolve_worksheet_zip_member(zf, sheet_name)
        if member is None:
            return None
        try:
            xml_bytes = zf.read(member)
        except KeyError:
            return None
        return _parse_hidden_cols_from_worksheet_xml(xml_bytes)
    finally:
        zf.close()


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
