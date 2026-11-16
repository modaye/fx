"""「提取证件信息」报表生成：一个证件类型一个工作簿。

按使用方的选择，输出粒度是**一类证件一个 Excel 文件**（而不是一个文件里塞
多个工作表）：拿到「建造师证.xlsx」就能直接当数据源用，列名与既有模板一致。

每个工作簿含：

- 表头：该类型的列 + 四个附加列（状态 / 到期日期 / 剩余天数 / 工作区内路径）；
- 数据行：一份材料一行，抽不到的字段留空（写 ``—`` 并置灰，便于区分「没有」与「没读到」）；
- 状态配色：与有效期报告同一套颜色，同一状态不会出现两种颜色；
- 行高与边框：数据行高 20，内容区带单元格边框。表内不写底部汇总文字。
"""

from __future__ import annotations

import io
import re
from dataclasses import dataclass, field
from datetime import date
from pathlib import Path

from loguru import logger
from openpyxl import Workbook
from openpyxl.utils import get_column_letter

from fx_certscan.cert_profile import CertProfile, ProfileSet
from fx_certscan.sheet_style import (
    display_path,
    write_header_row,
    write_status_cell,
    write_text_cell,
)
from fx_certscan.types import CertStatus

__all__ = [
    "EXTRA_COLUMNS",
    "InfoRow",
    "InfoSheetData",
    "build_info_workbooks",
    "group_rows_by_profile",
    "info_file_name",
    "row_from_values",
    "write_info_workbook",
]


EXTRA_COLUMNS: tuple[tuple[str, int], ...] = (
    ("状态", 12),
    ("到期日期", 14),
    ("剩余天数", 10),
    ("工作区内路径", 54),
)
"""每个工作簿末尾都会追加的列：判定结果 + 来源定位。"""

_SAFE_NAME_RE = re.compile(r'[\\/:*?"<>|\r\n\t]+')
"""文件名里不允许出现的字符（Windows 最严格）。"""


@dataclass
class InfoRow:
    """一份材料在信息表里的一行。"""

    profile_key: str = ""
    """该行归属的证件类型键（对应 :class:`~fx_certscan.cert_profile.CertProfile.key`）。"""

    values: dict[str, str] = field(default_factory=dict)
    """字段键 → 值（空串表示未抽到）。"""

    status: CertStatus | None = None
    expires_on: date | None = None
    days_left: int | None = None
    source_path: str = ""
    """工作区内路径，供用户回到原件核对。"""

    source_name: str = ""
    """文件名，报告出问题时便于在任务中心里指认。"""

    def value_of(self, key: str) -> str:
        return self.values.get(key, "")

    def is_empty(self) -> bool:
        """一行是否完全没有有效信息（只有路径与状态不算）。"""
        return not any(value.strip() for value in self.values.values())


@dataclass
class InfoSheetData:
    """一个证件类型对应的工作簿内容。"""

    profile: CertProfile
    rows: list[InfoRow] = field(default_factory=list)

    @property
    def row_count(self) -> int:
        return len(self.rows)

    def file_name(self, *, stamp: str | None = None) -> str:
        """``建造师证.xlsx`` 或带时间戳的 ``建造师证_20261114_2130.xlsx``。"""
        return info_file_name(self.profile.name, stamp=stamp)


def info_file_name(type_name: str, *, stamp: str | None = None) -> str:
    """
    生成信息表文件名。

    Args:
        type_name: 证件类型名（如「建造师证」）。
        stamp: 可选时间戳；给出时拼进文件名，避免多次提取互相覆盖。
    """
    safe = _SAFE_NAME_RE.sub("_", type_name).strip() or "证件"
    return f"{safe}_{stamp}.xlsx" if stamp else f"{safe}.xlsx"


def row_from_values(
    values: dict[str, str],
    *,
    profile_key: str = "",
    status: CertStatus | None = None,
    expires_on: date | None = None,
    days_left: int | None = None,
    source_path: str | Path = "",
    source_name: str = "",
) -> InfoRow:
    """便捷构造：把字段字典包成一行。"""
    return InfoRow(
        profile_key=profile_key,
        values=dict(values),
        status=status,
        expires_on=expires_on,
        days_left=days_left,
        source_path=display_path(source_path) if source_path else "",
        source_name=source_name,
    )


def group_rows_by_profile(
    rows: list[InfoRow],
    profile_set: ProfileSet,
) -> list[InfoSheetData]:
    """
    按证件类型分组。

    顺序沿用档案顺序，保证同一批输出每次的文件顺序与内容顺序一致。
    找不到档案的行不丢数据，统一挂到兜底类型。
    """
    buckets: dict[str, list[InfoRow]] = {}
    for row in rows:
        buckets.setdefault(row.profile_key, []).append(row)

    sheets: list[InfoSheetData] = []
    for profile in profile_set.profiles:
        bucket = buckets.pop(profile.key, [])
        if bucket:
            sheets.append(InfoSheetData(profile=profile, rows=bucket))

    leftovers = [row for bucket in buckets.values() for row in bucket]
    if leftovers:
        generic = profile_set.generic
        if generic is not None:
            sheets.append(InfoSheetData(profile=generic, rows=leftovers))
        else:
            logger.warning("有 {} 行找不到证件类型档案，且没有兜底档案，已丢弃", len(leftovers))
    return sheets


def build_info_workbooks(
    sheets: list[InfoSheetData],
    *,
    now: date | None = None,
) -> dict[str, bytes]:
    """
    生成各类型工作簿字节，键为文件名。

    只为有数据的类型生成文件——空表对用户没有价值，只会让人以为漏扫。

    Args:
        sheets: 已按类型分好组的数据。
        now: 汇总里显示的日期，默认系统日期；测试可注入。
    """
    result: dict[str, bytes] = {}
    for sheet in sheets:
        if not sheet.rows:
            continue
        result[sheet.file_name()] = write_info_workbook(sheet, now=now)
    return result


def write_info_workbook(sheet_data: InfoSheetData, *, now: date | None = None) -> bytes:
    """
    把一个类型的全部行写成工作簿字节。

    Raises:
        ValueError: 该类型没有任何行（调用方应先过滤，避免产出空表）。
    """
    if not sheet_data.rows:
        raise ValueError(f"「{sheet_data.profile.name}」没有任何数据行，不应生成文件")

    workbook = Workbook()
    sheet = workbook.active
    sheet.title = _sheet_title(sheet_data.profile)

    headers, widths = _headers_and_widths(sheet_data.profile)
    write_header_row(sheet, headers, widths)

    for offset, row in enumerate(sheet_data.rows):
        excel_row = offset + 2
        _write_data_row(sheet, excel_row, row, sheet_data.profile)
    # ``now`` 保留给已有调用方；结果表不再写生成日期或底部汇总。
    del now
    _finalize(sheet, len(sheet_data.rows) + 1, len(headers))

    buffer = io.BytesIO()
    workbook.save(buffer)
    return buffer.getvalue()


def _sheet_title(profile: CertProfile) -> str:
    """工作表名：类型名，超过 31 字或被 Excel 拒收时退回「证件信息」。"""
    name = _SAFE_NAME_RE.sub("_", profile.name).strip() or "证件信息"
    return name[:31] or "证件信息"


def _headers_and_widths(profile: CertProfile) -> tuple[list[str], list[int]]:
    headers = [column.header for column in profile.columns]
    widths = [column.width for column in profile.columns]
    for header, width in EXTRA_COLUMNS:
        headers.append(header)
        widths.append(width)
    return headers, widths


def _write_data_row(sheet, excel_row: int, row: InfoRow, profile: CertProfile) -> None:  # noqa: ANN001
    """写一行数据：字段列 + 状态列 + 到期日 + 剩余天数 + 路径。"""
    center_keys = _centered_field_keys(profile)
    for index, column in enumerate(profile.columns, start=1):
        write_text_cell(
            sheet,
            excel_row,
            index,
            row.value_of(column.field_key),
            center=column.field_key in center_keys,
        )

    base = len(profile.columns)
    write_status_cell(sheet, excel_row, base + 1, row.status)
    write_text_cell(
        sheet,
        excel_row,
        base + 2,
        row.expires_on.isoformat() if row.expires_on else "",
        center=True,
    )
    write_text_cell(
        sheet,
        excel_row,
        base + 3,
        "" if row.days_left is None else row.days_left,
        center=True,
    )
    write_text_cell(sheet, excel_row, base + 4, row.source_path, muted_when_empty=False)


def _centered_field_keys(profile: CertProfile) -> frozenset[str]:
    """居中显示的字段：性别、日期、身份证号这类短值，左对齐看着散。"""
    return frozenset(
        {
            "gender",
            "birth_date",
            "id_card",
            "issue_date",
            "grant_date",
            "valid_from",
            "valid_to",
            "use_valid_from",
            "use_valid_to",
            "valid_period",
        }
    )


def _finalize(sheet, last_data_row: int, column_count: int) -> None:  # noqa: ANN001
    """给数据区加筛选，长表也能按状态筛。"""
    if last_data_row >= 2:
        sheet.auto_filter.ref = f"A1:{get_column_letter(column_count)}{last_data_row}"
