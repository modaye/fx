"""Excel 工作簿元数据：sheet 列表解析与树视图/导入过滤共用。"""

from __future__ import annotations

from collections.abc import Mapping
from io import BytesIO
from pathlib import Path

from openpyxl import load_workbook

from fx.domain.dtos import NodeDTO

EXCEL_VISIBLE_SHEETS_KEY = "excel_visible_sheets"
"""节点 ``extra`` 中保存「在树中显示的 sheet 名称」列表；缺省表示显示工作簿内全部 sheet。"""

EXCEL_IMPORTED_SHEETS_KEY = "excel_imported_sheets"
"""导入当时工作簿里的全部 sheet 名称。用来区分「用户主动排除」和「后来新增」。"""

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


def visible_sheet_names(
    node: NodeDTO,
    data: bytes,
    *,
    respect_selection: bool = False,
) -> list[str]:
    """
    结合节点 ``extra`` 与当前文件字节，返回应在树中展示的 sheet 名称子序列。

    要区分两种情况：

    * **用户主动排除**：导入时取消了勾选。这些表不该出现在树里，必须尊重。
    * **名单过期**：工作簿后来增删过工作表。继续拿旧名单当白名单，
      新增的表永远进不了树（实测 ``date.xlsx`` 有 35 张表，树上只剩 17 张，前几张全丢）。

    用 ``excel_imported_sheets``（导入当时工作簿的全部表）区分两者：
    文件里出现当时没有的表，说明工作簿换过版本，按实际内容全部显示；
    文件里的表都在当时那份清单里，说明是用户自己的勾选，按名单过滤。

    Args:
        node: 工作簿文件节点。
        data: 当前工作簿字节。
        respect_selection: 强制按名单过滤，供需要精确回放的场景使用。

    Returns:
        按工作簿内顺序排列的工作表名。
    """
    all_names = list_sheet_names_from_bytes(data)
    if not all_names:
        return []
    raw = None
    imported = None
    if isinstance(node.extra, Mapping):
        raw = node.extra.get(EXCEL_VISIBLE_SHEETS_KEY)
        imported = node.extra.get(EXCEL_IMPORTED_SHEETS_KEY)
    if not isinstance(raw, list):
        return all_names
    chosen = [str(x) for x in raw if isinstance(x, (str, int, float))]
    if not chosen:
        return all_names
    chosen_set = set(chosen)
    if respect_selection:
        return [n for n in all_names if n in chosen_set]
    if isinstance(imported, list):
        imported_set = {str(x) for x in imported if isinstance(x, (str, int, float))}
        if set(all_names) - imported_set:
            # 文件里出现了导入时没有的表：工作簿换过版本，按实际内容全部显示。
            return all_names
        return [n for n in all_names if n in chosen_set]
    # 旧节点没有记录导入时的全表清单，无法区分"用户排除"和"后来新增"。
    # 这种情况下宁可多显示：漏表比多显示更难排查（用户会以为文件坏了）。
    return all_names


def excel_import_file_extra(
    filename: str,
    sheet_names: list[str] | None,
    *,
    all_sheet_names: list[str] | None = None,
) -> dict[str, list[str]] | None:
    """
    把用户勾选的工作表写成节点 extra。不是工作簿，或没有选择时，返回 None。

    ``all_sheet_names`` 是导入当时工作簿里的全部表。一起记下来，
    以后才能分清"用户主动排除的表"和"工作簿后来新增的表"：
    没有这份基准，就无法判断名单是不是过期了。
    """
    if sheet_names is None or not is_workbook_filename(filename):
        return None
    extra: dict[str, list[str]] = {EXCEL_VISIBLE_SHEETS_KEY: list(sheet_names)}
    if all_sheet_names:
        extra[EXCEL_IMPORTED_SHEETS_KEY] = list(all_sheet_names)
    return extra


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
