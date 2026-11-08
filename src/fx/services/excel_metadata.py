"""Excel 工作簿元数据：sheet 列表解析与树视图/导入过滤共用。"""

from __future__ import annotations

from collections.abc import Mapping
from io import BytesIO
from pathlib import Path

from openpyxl import load_workbook

from fx.domain.dtos import NodeDTO

EXCEL_VISIBLE_SHEETS_KEY = "excel_visible_sheets"
"""节点 ``extra`` 中保存「在树中显示的 sheet 名称」列表；缺省表示显示工作簿内全部 sheet。"""

_WORKBOOK_SUFFIXES = frozenset({".xlsx", ".xlsm"})


def is_workbook_filename(name: str) -> bool:
    """是否为 Open XML 电子表格（不含旧版二进制 .xls）。"""
    lower = name.lower()
    return any(lower.endswith(s) for s in _WORKBOOK_SUFFIXES)


def is_workbook_extension(extension: str) -> bool:
    """扩展名（含点、大小写不限）是否指向 Open XML 电子表格。"""
    return extension.lower() in _WORKBOOK_SUFFIXES


def is_workbook_node(node: NodeDTO) -> bool:
    """文件节点且扩展名像 Excel 工作簿。"""
    return node.is_file and is_workbook_filename(node.name)


def list_sheet_names_from_bytes(data: bytes) -> list[str]:
    """
    自内存解析工作簿中的全部 worksheet 名称（顺序与 Excel 一致）。

    使用只读模式以降低内存占用。
    """
    bio = BytesIO(data)
    wb = load_workbook(bio, read_only=True, data_only=True)
    try:
        return list(wb.sheetnames)
    finally:
        wb.close()


def list_sheet_names_from_path(path: Path) -> list[str]:
    """从本地路径读取 sheet 名称列表。"""
    data = path.read_bytes()
    return list_sheet_names_from_bytes(data)


def visible_sheet_names(node: NodeDTO, data: bytes) -> list[str]:
    """
    结合节点 ``extra`` 与当前文件字节，返回应在树中展示的 sheet 名称子序列。

    ``extra[excel_visible_sheets]`` 若为 ``list[str]``，则仅保留仍存在于工作簿中的名称并保持文件内顺序；
    若缺省或非列表，则返回全部 sheet。
    """
    all_names = list_sheet_names_from_bytes(data)
    if not all_names:
        return []
    raw = None
    if isinstance(node.extra, Mapping):
        raw = node.extra.get(EXCEL_VISIBLE_SHEETS_KEY)
    if not isinstance(raw, list):
        return all_names
    chosen = [str(x) for x in raw if isinstance(x, (str, int, float))]
    chosen_set = set(chosen)
    return [n for n in all_names if n in chosen_set]


def excel_import_file_extra(filename: str, sheet_names: list[str] | None) -> dict[str, list[str]] | None:
    """把用户勾选的工作表写成节点 extra。不是工作簿，或没有选择时，返回 None。"""
    if sheet_names is None or not is_workbook_filename(filename):
        return None
    return {EXCEL_VISIBLE_SHEETS_KEY: list(sheet_names)}


__all__ = [
    "EXCEL_VISIBLE_SHEETS_KEY",
    "excel_import_file_extra",
    "is_workbook_extension",
    "is_workbook_filename",
    "is_workbook_node",
    "list_sheet_names_from_bytes",
    "list_sheet_names_from_path",
    "visible_sheet_names",
]
