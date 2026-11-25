"""证件扫描结果表的公共样式与单元格工具。

有效期报告与「提取证件信息」报表都要按状态配色、都要统一路径分隔符。
把这些放一处，避免两份报表对同一状态给出不同颜色。
"""

from __future__ import annotations

from collections.abc import Iterable
from datetime import date
from typing import Any

from openpyxl.styles import Alignment, Border, Font, PatternFill, Side
from openpyxl.utils import get_column_letter
from openpyxl.worksheet.worksheet import Worksheet

from fx_certscan.types import CertStatus

__all__ = [
    "CENTER_ALIGN",
    "CONTENT_ROW_HEIGHT",
    "HEADER_FILL",
    "HEADER_FONT",
    "LEFT_ALIGN",
    "MUTED_TEXT_COLOR",
    "STATUS_STYLES",
    "TABLE_BORDER",
    "TEXT_COLOR",
    "apply_fitted_widths",
    "display_path",
    "fitted_column_width",
    "format_date_cell",
    "status_style",
    "write_header_row",
    "write_status_cell",
    "write_text_cell",
]


_FIT_MIN_WIDTH = 8
"""列宽下限。再窄的话，两个字的表头会被挤成省略号。"""

_FIT_MAX_WIDTH = 120
"""列宽上限。OCR 摘要可以很长，不设上限会把整张表撑到无法浏览。"""

_FIT_PADDING = 2
"""在最长文字之外再留出的字符数，避免文字贴着单元格右边框。"""


HEADER_FILL = PatternFill("solid", fgColor="1976D2")
"""表头底色（深蓝）。"""

HEADER_FONT = Font(bold=True, color="FFFFFF", size=10)

TEXT_COLOR = "212121"
"""正文字色（近黑），比纯黑柔和。"""

MUTED_TEXT_COLOR = "9E9E9E"
"""空值占位（``—``）用色，避免和真实数据混淆。"""

CENTER_ALIGN = Alignment(horizontal="center", vertical="center")
LEFT_ALIGN = Alignment(horizontal="left", vertical="center")

_THIN = Side(style="thin", color="666666")
TABLE_BORDER = Border(left=_THIN, right=_THIN, top=_THIN, bottom=_THIN)
"""内容区单元格边框。颜色取深灰，打印和浅色底上都能看见格线。"""

CONTENT_ROW_HEIGHT = 20
"""数据行行高。比 Excel 默认的 15 略高，中文和状态色块不显得挤。"""

STATUS_STYLES: dict[CertStatus, tuple[str, str]] = {
    CertStatus.EXPIRED: ("FFE0E0", "B71C1C"),
    CertStatus.URGENT: ("FFF3CD", "8D6E00"),
    CertStatus.VALID: ("E8F5E9", "1B5E20"),
    CertStatus.PERMANENT: ("E3F2FD", "0D47A1"),
    CertStatus.NOT_QUALIFIED: ("FFD8D8", "A00000"),
    CertStatus.NEEDS_REVIEW: ("FFE9C7", "7A4F00"),
    CertStatus.UNRECOGNIZED: ("EEEEEE", "616161"),
    CertStatus.ERROR: ("FFEBEE", "B71C1C"),
}
"""状态配色（底色 / 字色）。两份报表共用，保证同一状态颜色一致。"""


def status_style(status: CertStatus | None) -> tuple[str, str]:
    """取状态配色；未知状态退回白底黑字。"""
    if status is None:
        return "FFFFFF", "000000"
    return STATUS_STYLES.get(status, ("FFFFFF", "000000"))


def display_path(path: Any) -> str:
    """
    统一路径分隔符为 ``/``。

    ``Path`` 在 Windows 上会把 ``/`` 规整成 ``\\``，而工作区展示路径统一用 ``/``；
    这里只做分隔符替换，不做 ``resolve()``，避免把虚拟路径变成磁盘绝对路径。
    """
    return str(path).replace("\\\\", "/").replace("\\", "/")


def fitted_column_width(values: Iterable[object]) -> float:
    """
    按一列里已经写好的文字估算 Excel 列宽。

    中文和全角字符按 2 计，英文和数字按 1 计，多行只看最长的那一行，
    再留两个字符的边距。结果夹在 8 和 120 之间。
    """
    longest = 0.0
    for value in values:
        longest = max(longest, _text_display_units(value))
    width = longest + _FIT_PADDING
    if width < _FIT_MIN_WIDTH:
        return float(_FIT_MIN_WIDTH)
    if width > _FIT_MAX_WIDTH:
        return float(_FIT_MAX_WIDTH)
    return float(width)


def apply_fitted_widths(sheet: Worksheet, *, column_count: int, last_row: int) -> None:
    """按已写入的单元格（含表头）重设每一列的宽度。"""
    bottom = max(1, last_row)
    for column in range(1, column_count + 1):
        values = [sheet.cell(row=row, column=column).value for row in range(1, bottom + 1)]
        sheet.column_dimensions[get_column_letter(column)].width = fitted_column_width(values)


def _text_display_units(value: object) -> float:
    """一个单元格在 Excel 里大约占多少个字符宽。空值记 0。"""
    if value is None:
        return 0.0
    longest = 0.0
    for line in str(value).splitlines() or [""]:
        units = 0.0
        for char in line:
            units += 2.0 if ord(char) > 127 else 1.0
        if units > longest:
            longest = units
    return longest


def write_header_row(
    sheet: Worksheet,
    headers: tuple[str, ...] | list[str],
    widths: tuple[int, ...] | list[int],
    *,
    freeze: str = "A2",
) -> None:
    """写表头：深蓝底白字、居中、加边框、设列宽、冻结首行。"""
    for column, (title, width) in enumerate(zip(headers, widths, strict=True), start=1):
        cell = sheet.cell(row=1, column=column, value=title)
        cell.fill = HEADER_FILL
        cell.font = HEADER_FONT
        cell.alignment = CENTER_ALIGN
        cell.border = TABLE_BORDER
        sheet.column_dimensions[get_column_letter(column)].width = width
    sheet.row_dimensions[1].height = 22
    sheet.freeze_panes = freeze


def write_text_cell(
    sheet: Worksheet,
    row: int,
    column: int,
    value: Any,
    *,
    center: bool = False,
    muted_when_empty: bool = True,
    number_format: str | None = None,
) -> None:
    """
    写一个普通单元格。

    空值统一写 ``—`` 并用浅灰字：报表是给人看的，
    空白单元格会被当成「没读到」或「不应该有」，``—`` 则明确表示此处无内容。
    """
    display = value
    is_empty = value is None or (isinstance(value, str) and not value.strip())
    if is_empty and muted_when_empty:
        display = "—"
    cell = sheet.cell(row=row, column=column, value=display)
    cell.border = TABLE_BORDER
    cell.font = Font(size=10, color=MUTED_TEXT_COLOR if (is_empty and muted_when_empty) else TEXT_COLOR)
    cell.alignment = CENTER_ALIGN if center else LEFT_ALIGN
    sheet.row_dimensions[row].height = CONTENT_ROW_HEIGHT
    if number_format is not None and not is_empty:
        cell.number_format = number_format


def write_status_cell(
    sheet: Worksheet,
    row: int,
    column: int,
    status: CertStatus | None,
    *,
    text: str | None = None,
) -> None:
    """写状态单元格：加粗并按状态配色。"""
    background, foreground = status_style(status)
    cell = sheet.cell(row=row, column=column, value=text if text is not None else (status.value if status else ""))
    cell.fill = PatternFill("solid", fgColor=background)
    cell.font = Font(size=10, color=foreground, bold=True)
    cell.alignment = CENTER_ALIGN
    cell.border = TABLE_BORDER
    sheet.row_dimensions[row].height = CONTENT_ROW_HEIGHT


def format_date_cell(value: date | None) -> str:
    """日期统一写成 ``yyyy-mm-dd``；空值返回空串交由调用方决定占位符。"""
    return value.isoformat() if value is not None else ""
