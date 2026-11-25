"""「提取证件信息」报表生成：一个证件类型一个工作簿。

按使用方的选择，输出粒度是**一类证件一个 Excel 文件**（而不是一个文件里塞
多个工作表）：拿到「建造师证.xlsx」就能直接当数据源用，列名与既有模板一致。

每个工作簿含：

- 表头：该类型的列 + 附加列（状态 / 到期日期 / 剩余天数 / 工作区内路径）。
  类型自己已经有同名列时不再追加，避免质检员证出现两个「到期日期」。
  参保证明再在「剩余天数」和「工作区内路径」之间加上「缴费月份」「缺失月份」，
  数值与检查有效期用的是同一次缴费核对；
- 「有效期限」在命中「发证日 + N 年」或「永久有效」时，写规则里配置的期限，
  不写证面上抽到的另一段文字；类型列里的「到期日期」用同一次判定的到期日；
- 数据行：一份材料一行，抽不到的字段留空（写 ``—`` 并置灰，便于区分「没有」与「没读到」）；
- 状态配色：与有效期报告同一套颜色，同一状态不会出现两种颜色；
- 行高与边框：数据行高 20，内容区带单元格边框。表内不写底部汇总文字；
- 列宽：默认按单元格内容适应，调用方可以关掉，改回类型里配置的固定列宽。
"""

from __future__ import annotations

import io
import re
from collections.abc import Mapping
from dataclasses import dataclass, field
from datetime import date
from pathlib import Path

from loguru import logger
from openpyxl import Workbook
from openpyxl.utils import get_column_letter

from fx_certscan.cert_profile import CertProfile, ProfileSet
from fx_certscan.sheet_style import (
    apply_fitted_widths,
    display_path,
    write_header_row,
    write_status_cell,
    write_text_cell,
)
from fx_certscan.types import CertStatus, Verdict

__all__ = [
    "EXTRA_COLUMNS",
    "InfoRow",
    "InfoSheetData",
    "PAYMENT_COLUMNS",
    "build_info_workbooks",
    "group_rows_by_profile",
    "info_file_name",
    "profile_includes_payment_months",
    "row_from_values",
    "write_info_workbook",
]


EXTRA_COLUMNS: tuple[tuple[str, int], ...] = (
    ("状态", 12),
    ("到期日期", 14),
    ("剩余天数", 10),
    ("工作区内路径", 54),
)
"""
每个工作簿末尾都会追加的列：判定结果 + 来源定位。

类型列里已经有同名表头时跳过。质检员证的列定义本身含「到期日期」，
再追加一列会让同一张表出现两个到期日期。
"""

PAYMENT_COLUMNS: tuple[tuple[str, int], ...] = (
    ("缴费月份", 36),
    ("缺失月份", 28),
)
"""参保证明信息表在「剩余天数」之后追加的列，与有效期报告的同名列对齐。"""

_PAYMENT_PROFILE_KEY = "social_insurance"
"""内置参保证明档案的类型键。改名后仍靠这个键认出该类型。"""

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
    covered_months: str = ""
    """识别到的缴费月份。只有参保证明表会写出这一列。"""

    missing_months: str = ""
    """窗口内缺失的缴费月份。已覆盖时为「无」。"""

    source_path: str = ""
    """工作区内路径，供用户回到原件核对。"""

    source_name: str = ""
    """文件名，报告出问题时便于在任务中心里指认。"""

    configured_period: str = ""
    """
    命中规则后应写入「有效期限」的文字，例如 ``5年``、``长期``。

    空串表示这一列沿用抽取值。来自 :attr:`fx_certscan.types.Verdict.configured_period`。
    """

    def value_of(self, key: str) -> str:
        return self.values.get(key, "")

    def is_empty(self) -> bool:
        """一行是否完全没有有效信息（只有路径与状态不算）。"""
        return not any(value.strip() for value in self.values.values())

    @classmethod
    def from_verdict(
        cls,
        *,
        profile_key: str,
        values: Mapping[str, str],
        verdict: Verdict | None,
        source_path: str,
        source_name: str = "",
    ) -> InfoRow:
        """用字段抽取结果和有效期判定结果组成一行。

        缴费月份写在行上，而不是塞进 ``values``：它们来自缴费核对，
        不是证件上的一个标签字段，只有参保证明表会把它们画出来。
        """
        return cls(
            profile_key=profile_key,
            values=dict(values),
            status=None if verdict is None else verdict.status,
            expires_on=None if verdict is None else verdict.expires_on,
            days_left=None if verdict is None else verdict.days_left,
            covered_months="" if verdict is None else verdict.covered_months,
            missing_months="" if verdict is None else verdict.missing_months,
            source_path=source_path,
            source_name=source_name,
            configured_period="" if verdict is None else verdict.configured_period,
        )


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
    covered_months: str = "",
    missing_months: str = "",
    source_path: str | Path = "",
    source_name: str = "",
    configured_period: str = "",
) -> InfoRow:
    """便捷构造：把字段字典包成一行。"""
    return InfoRow(
        profile_key=profile_key,
        values=dict(values),
        status=status,
        expires_on=expires_on,
        days_left=days_left,
        covered_months=covered_months,
        missing_months=missing_months,
        source_path=display_path(source_path) if source_path else "",
        source_name=source_name,
        configured_period=configured_period,
    )


def profile_includes_payment_months(profile: CertProfile) -> bool:
    """参保证明的信息表要带上缴费月份和缺失月份。

    内置档案靠类型键识别，这样用户把显示名改掉也不会丢列；
    自己新建、名字就叫「参保证明」的类型同样带上。
    """
    if profile.key == _PAYMENT_PROFILE_KEY:
        return True
    return profile.name.strip() == "参保证明"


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
    fit_columns: bool = True,
) -> dict[str, bytes]:
    """
    生成各类型工作簿字节，键为文件名。

    只为有数据的类型生成文件——空表对用户没有价值，只会让人以为漏扫。

    Args:
        sheets: 已按类型分好组的数据。
        now: 汇总里显示的日期，默认系统日期；测试可注入。
        fit_columns: 为真时按单元格内容调整列宽；为假时使用类型里配置的固定列宽。
    """
    result: dict[str, bytes] = {}
    for sheet in sheets:
        if not sheet.rows:
            continue
        result[sheet.file_name()] = write_info_workbook(sheet, now=now, fit_columns=fit_columns)
    return result


def write_info_workbook(
    sheet_data: InfoSheetData,
    *,
    now: date | None = None,
    fit_columns: bool = True,
) -> bytes:
    """
    把一个类型的全部行写成工作簿字节。

    Args:
        sheet_data: 一个证件类型的全部行。
        now: 保留给已有调用方；结果表不再写生成日期。
        fit_columns: 为真时按单元格内容调整列宽。默认开启。

    Raises:
        ValueError: 该类型没有任何行（调用方应先过滤，避免产出空表）。
    """
    if not sheet_data.rows:
        raise ValueError(f"「{sheet_data.profile.name}」没有任何数据行，不应生成文件")

    workbook = Workbook()
    sheet = workbook.active
    sheet.title = _sheet_title(sheet_data.profile)

    columns = _sheet_columns(sheet_data.profile)
    headers = [column.header for column in columns]
    widths = [column.width for column in columns]
    write_header_row(sheet, headers, widths)

    for offset, row in enumerate(sheet_data.rows):
        excel_row = offset + 2
        _write_data_row(sheet, excel_row, row, columns)
    # ``now`` 保留给已有调用方；结果表不再写生成日期或底部汇总。
    del now
    last_row = len(sheet_data.rows) + 1
    _finalize(sheet, last_row, len(headers))
    if fit_columns:
        apply_fitted_widths(sheet, column_count=len(columns), last_row=last_row)

    buffer = io.BytesIO()
    workbook.save(buffer)
    return buffer.getvalue()


def _sheet_title(profile: CertProfile) -> str:
    """工作表名：类型名，超过 31 字或被 Excel 拒收时退回「证件信息」。"""
    name = _SAFE_NAME_RE.sub("_", profile.name).strip() or "证件信息"
    return name[:31] or "证件信息"


@dataclass(frozen=True, slots=True)
class _SheetColumn:
    """信息表中的一列：表头、固定列宽，以及这一格该写什么。"""

    header: str
    width: int
    role: str
    """``field`` / ``status`` / ``expires`` / ``days`` / ``covered`` / ``missing`` / ``path``。"""

    field_key: str = ""


_EXTRA_ROLES = {
    "状态": "status",
    "到期日期": "expires",
    "剩余天数": "days",
    "工作区内路径": "path",
}
"""附加列的表头对应写单元格时的角色。顺序与 :data:`EXTRA_COLUMNS` 一致。"""


def _sheet_columns(profile: CertProfile) -> tuple[_SheetColumn, ...]:
    """列顺序：类型自己的列，然后是状态等附加列，参保证明再加缴费两列。

    已经出现过的表头不再追加。质检员证自己配置了「到期日期」，
    附加列里的同名列必须让开，否则一张表里会有两个到期日期。
    """
    columns = [
        _SheetColumn(column.header, column.width, "field", column.field_key)
        for column in profile.columns
    ]
    present = {column.header for column in columns}
    for header, width in EXTRA_COLUMNS:
        if header == "工作区内路径" and profile_includes_payment_months(profile):
            for pay_header, pay_width in PAYMENT_COLUMNS:
                if pay_header in present:
                    continue
                role = "covered" if pay_header == "缴费月份" else "missing"
                columns.append(_SheetColumn(pay_header, pay_width, role))
                present.add(pay_header)
        if header in present:
            continue
        columns.append(_SheetColumn(header, width, _EXTRA_ROLES[header]))
        present.add(header)
    return tuple(columns)


def _write_data_row(sheet, excel_row: int, row: InfoRow, columns: tuple[_SheetColumn, ...]) -> None:  # noqa: ANN001
    """按列角色写一行。数据区全部水平、垂直居中。"""
    for index, column in enumerate(columns, start=1):
        if column.role == "field":
            write_text_cell(
                sheet,
                excel_row,
                index,
                _field_display(row, column),
                center=True,
            )
        elif column.role == "status":
            write_status_cell(sheet, excel_row, index, row.status)
        elif column.role == "expires":
            write_text_cell(
                sheet,
                excel_row,
                index,
                row.expires_on.isoformat() if row.expires_on else "",
                center=True,
            )
        elif column.role == "days":
            write_text_cell(
                sheet,
                excel_row,
                index,
                "" if row.days_left is None else row.days_left,
                center=True,
            )
        elif column.role == "covered":
            write_text_cell(sheet, excel_row, index, row.covered_months, center=True)
        elif column.role == "missing":
            write_text_cell(sheet, excel_row, index, row.missing_months, center=True)
        elif column.role == "path":
            write_text_cell(
                sheet,
                excel_row,
                index,
                row.source_path,
                center=True,
                muted_when_empty=False,
            )
        else:
            logger.warning("未知的信息表列角色: {}", column.role)


def _field_display(row: InfoRow, column: _SheetColumn) -> str:
    """
    取这一列要写进单元格的文字。

    「有效期限」优先用规则配置（``3年`` / ``长期``），证面原文只在没有配置时保留。
    类型列里名为「到期日期」的那一列，用判定得到的到期日，与状态、剩余天数同一套结果。
    """
    if column.header == "到期日期" and row.expires_on is not None:
        return row.expires_on.isoformat()
    if row.configured_period and _column_shows_configured_period(column):
        return row.configured_period
    return row.value_of(column.field_key)


def _column_shows_configured_period(column: _SheetColumn) -> bool:
    """这一列是不是「有效期限」：字段键或表头对上即可，改了列名也不丢配置。"""
    return column.field_key == "valid_period" or column.header == "有效期限"


def _finalize(sheet, last_data_row: int, column_count: int) -> None:  # noqa: ANN001
    """给数据区加筛选，长表也能按状态筛。"""
    if last_data_row >= 2:
        sheet.auto_filter.ref = f"A1:{get_column_letter(column_count)}{last_data_row}"
