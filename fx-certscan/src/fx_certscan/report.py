"""Excel 报告生成：带状态配色、冻结表头与汇总行。

报告默认放在被扫描目录的同级，文件名带时间戳，避免多次扫描互相覆盖。
"""

from __future__ import annotations

import io
from datetime import datetime
from pathlib import Path

from loguru import logger
from openpyxl import Workbook
from openpyxl.styles import Alignment, Border, Font, PatternFill, Side
from openpyxl.utils import get_column_letter
from openpyxl.worksheet.worksheet import Worksheet

from fx_certscan.types import CertStatus, ScanSummary

__all__ = [
    "REPORT_NAME_TEMPLATE",
    "ReportWriteError",
    "build_report_bytes",
    "default_report_path",
    "write_report",
]


REPORT_NAME_TEMPLATE = "{folder}_有效期扫描_{stamp}.xlsx"

_HEADERS: tuple[str, ...] = (
    "序号",
    "文件名",
    "状态",
    "到期日期",
    "剩余天数",
    "判定依据",
    "命中规则",
    "OCR 摘要",
    "工作区内路径",
)

_COLUMN_WIDTHS: tuple[int, ...] = (6, 34, 12, 13, 10, 52, 26, 46, 60)

# 状态配色（底色 / 字色）
_STATUS_STYLE: dict[CertStatus, tuple[str, str]] = {
    CertStatus.EXPIRED: ("FFE0E0", "B71C1C"),
    CertStatus.URGENT: ("FFF3CD", "8D6E00"),
    CertStatus.VALID: ("E8F5E9", "1B5E20"),
    CertStatus.PERMANENT: ("E3F2FD", "0D47A1"),
    CertStatus.UNRECOGNIZED: ("EEEEEE", "616161"),
    CertStatus.ERROR: ("FFEBEE", "B71C1C"),
}

_THIN = Side(style="thin", color="D0D0D0")
_BORDER = Border(left=_THIN, right=_THIN, top=_THIN, bottom=_THIN)
_SNIPPET_LIMIT = 300


class ReportWriteError(RuntimeError):
    """报告写入失败（如目标文件被 Excel 占用）。"""


def default_report_path(folder: Path, *, now: datetime | None = None) -> Path:
    """
    默认报告路径：放在 ``folder`` 的**同级**目录，文件名带时间戳。

    这样多份报告不会互相覆盖，也不会污染被扫描的目录本身。
    """
    stamp = (now or datetime.now()).strftime("%Y%m%d_%H%M%S")
    name = REPORT_NAME_TEMPLATE.format(folder=folder.name or "根目录", stamp=stamp)
    return folder.parent / name


def write_report(summary: ScanSummary, output_path: Path) -> Path:
    """
    写出 Excel 报告。

    Args:
        summary: 扫描汇总。
        output_path: 目标 ``.xlsx`` 路径；父目录不存在会自动创建。

    Returns:
        实际写入的路径。

    Raises:
        ReportWriteError: 目标文件被占用或无写权限。
    """
    payload = build_report_bytes(summary)
    output_path.parent.mkdir(parents=True, exist_ok=True)
    try:
        output_path.write_bytes(payload)
    except OSError as exc:
        logger.warning("写入 Excel 报告失败: {} ({})", output_path, exc)
        raise ReportWriteError(f"无法写入报告文件（可能被 Excel 占用）：{exc}") from exc
    return output_path


def build_report_bytes(summary: ScanSummary) -> bytes:
    """
    在内存中生成报告并返回字节。

    宿主若要写入工作区（虚拟文件系统）而不是磁盘，直接用这个函数，
    不必先落临时文件再读回来。

    Raises:
        ReportWriteError: openpyxl 生成失败。
    """
    workbook = Workbook()
    sheet = workbook.active
    sheet.title = "有效期扫描"

    _write_header(sheet)
    row_index = 2
    for seq, result in enumerate(summary.results, start=1):
        _write_row(sheet, row_index, seq, result)
        row_index += 1

    _write_summary(sheet, row_index + 1, summary)
    _finalize(sheet, row_index)

    buffer = io.BytesIO()
    try:
        workbook.save(buffer)
    except Exception as exc:  # noqa: BLE001
        logger.warning("生成 Excel 报告失败: {}", exc)
        raise ReportWriteError(f"生成报告失败：{exc}") from exc
    return buffer.getvalue()


def _write_header(sheet: Worksheet) -> None:
    header_fill = PatternFill("solid", fgColor="1976D2")
    header_font = Font(bold=True, color="FFFFFF", size=10)
    for column, title in enumerate(_HEADERS, start=1):
        cell = sheet.cell(row=1, column=column, value=title)
        cell.fill = header_fill
        cell.font = header_font
        cell.alignment = Alignment(horizontal="center", vertical="center")
        cell.border = _BORDER
        sheet.column_dimensions[get_column_letter(column)].width = _COLUMN_WIDTHS[column - 1]
    sheet.row_dimensions[1].height = 22
    sheet.freeze_panes = "A2"


def _write_row(sheet: Worksheet, row: int, seq: int, result) -> None:  # noqa: ANN001
    status = result.status
    bg, fg = _STATUS_STYLE.get(status, ("FFFFFF", "000000"))
    fill = PatternFill("solid", fgColor=bg)

    values = (
        seq,
        result.filename,
        status.value,
        result.expires_text,
        result.days_left_text,
        result.verdict.reason,
        result.verdict.rule_name or "—",
        _snippet(result.ocr_text),
        _display_path(result.path),
    )
    for column, value in enumerate(values, start=1):
        cell = sheet.cell(row=row, column=column, value=value)
        cell.border = _BORDER
        cell.fill = fill
        cell.font = Font(size=10, color=fg if column == 3 else "212121",
                         bold=column == 3)
        if column in (1, 3, 4, 5):
            cell.alignment = Alignment(horizontal="center", vertical="center")
        else:
            cell.alignment = Alignment(horizontal="left", vertical="center", wrap_text=False)


def _snippet(text: str, limit: int = _SNIPPET_LIMIT) -> str:
    flat = " ".join(str(text).split())
    return flat if len(flat) <= limit else flat[:limit] + "…"


def _display_path(path) -> str:  # noqa: ANN001
    """
    统一路径分隔符为 ``/``。

    ``Path`` 在 Windows 上会把 ``/`` 规整成 ``\\\\``，而工作区展示路径统一用 ``/``；
    这里只做分隔符替换，不做 ``resolve()``，避免把虚拟路径变成磁盘绝对路径。
    """
    return str(path).replace("\\\\", "/").replace("\\", "/")


def _write_summary(sheet: Worksheet, row: int, summary: ScanSummary) -> None:
    total = summary.total
    lines = [
        f"扫描合计：{total} 张",
        f"已过期：{summary.count(CertStatus.EXPIRED)} 张",
        f"即将过期：{summary.count(CertStatus.URGENT)} 张",
        f"有效：{summary.count(CertStatus.VALID)} 张",
        f"永久有效：{summary.count(CertStatus.PERMANENT)} 张",
        f"未识别：{summary.count(CertStatus.UNRECOGNIZED)} 张",
        f"识别失败：{summary.count(CertStatus.ERROR)} 张",
    ]
    if summary.cancelled:
        lines.append("（扫描被用户中止，仅包含已处理部分）")

    cell = sheet.cell(row=row, column=1, value="　".join(lines))
    cell.font = Font(bold=True, size=10)
    cell.alignment = Alignment(horizontal="left", vertical="center")
    sheet.merge_cells(start_row=row, start_column=1, end_row=row, end_column=len(_HEADERS))


def _finalize(sheet: Worksheet, last_data_row: int) -> None:
    """设置自动筛选，范围覆盖表头到数据末行。"""
    if last_data_row >= 2:
        sheet.auto_filter.ref = f"A1:{get_column_letter(len(_HEADERS))}{last_data_row}"
