"""Excel 报告生成：带状态配色、冻结表头与单元格边框。

报告默认放在被扫描目录同级的「证件扫描结果」文件夹里，文件名带时间戳，
避免多次扫描互相覆盖，也不再把 xlsx 散落在目录顶层。
"""

from __future__ import annotations

import io
from datetime import datetime
from pathlib import Path

from loguru import logger
from openpyxl import Workbook
from openpyxl.styles import Font, PatternFill
from openpyxl.utils import get_column_letter
from openpyxl.worksheet.worksheet import Worksheet

from fx_certscan.sheet_style import (
    CENTER_ALIGN,
    CONTENT_ROW_HEIGHT,
    HEADER_FILL,
    HEADER_FONT,
    STATUS_STYLES,
    TABLE_BORDER,
    apply_fitted_widths,
    display_path,
    status_style,
)
from fx_certscan.types import CertStatus, ScanSummary

__all__ = [
    "REPORT_NAME_TEMPLATE",
    "RESULT_FOLDER_NAME",
    "ReportWriteError",
    "build_report_bytes",
    "default_report_path",
    "result_directory",
    "write_report",
]


RESULT_FOLDER_NAME = "证件扫描结果"
"""有效期报告和信息提取表的默认输出文件夹名。不存在时由调用方创建。"""


REPORT_NAME_TEMPLATE = "{folder}_有效期扫描_{stamp}.xlsx"

_HEADERS: tuple[str, ...] = (
    "序号",
    "工作区内路径",
    "来源",
    "状态",
    "到期日期",
    "剩余天数",
    "缴费月份",
    "缺失月份",
    "月份来源",
    "判定依据",
    "命中规则",
    "OCR 摘要",
)

_COLUMN_WIDTHS: tuple[int, ...] = (6, 60, 14, 12, 13, 10, 28, 22, 14, 56, 26, 46)

_BORDER = TABLE_BORDER
"""与「提取证件信息」报表共用同一套边框，两份表的观感不会分叉。"""

_STATUS_STYLE = STATUS_STYLES
"""状态配色与信息表共用，同一状态不会出现两种颜色。"""

_SNIPPET_LIMIT = 300

_STATUS_COLUMN = 4
"""「状态」列（1 基），需要加粗并跟随状态配色。"""


class ReportWriteError(RuntimeError):
    """报告写入失败（如目标文件被 Excel 占用）。"""


def result_directory(folder: Path) -> Path:
    """
    结果目录：与被扫描目录同级的「证件扫描结果」。

    扫描对象已经是盘符根（没有更上一级可写）时，改放在该目录内部。
    """
    parent = folder.parent
    base = folder if parent == folder else parent
    return base / RESULT_FOLDER_NAME


def default_report_path(folder: Path, *, now: datetime | None = None) -> Path:
    """
    默认报告路径：``folder`` 同级的「证件扫描结果」下，文件名带时间戳。

    多次扫描不会互相覆盖，xlsx 也不会散落在被扫描目录的上一级。
    """
    stamp = (now or datetime.now()).strftime("%Y%m%d_%H%M%S")
    name = REPORT_NAME_TEMPLATE.format(folder=folder.name or "根目录", stamp=stamp)
    return result_directory(folder) / name


def write_report(summary: ScanSummary, output_path: Path, *, fit_columns: bool = True) -> Path:
    """
    写出 Excel 报告。

    Args:
        summary: 扫描汇总。
        output_path: 目标 ``.xlsx`` 路径；父目录不存在会自动创建。
        fit_columns: 为真时按单元格内容调整列宽。默认开启。

    Returns:
        实际写入的路径。

    Raises:
        ReportWriteError: 目标文件被占用或无写权限。
    """
    payload = build_report_bytes(summary, fit_columns=fit_columns)
    output_path.parent.mkdir(parents=True, exist_ok=True)
    try:
        output_path.write_bytes(payload)
    except OSError as exc:
        logger.warning("写入 Excel 报告失败: {} ({})", output_path, exc)
        raise ReportWriteError(f"无法写入报告文件（可能被 Excel 占用）：{exc}") from exc
    return output_path


def build_report_bytes(summary: ScanSummary, *, fit_columns: bool = True) -> bytes:
    """
    在内存中生成报告并返回字节。

    宿主若要写入工作区（虚拟文件系统）而不是磁盘，直接用这个函数，
    不必先落临时文件再读回来。

    报告含两张工作表：

    - ``有效期扫描``：逐条结果。独立图片一行；Word 按整份文档一行
      （正文、表格与内嵌图片已经合并判定）；
    - ``按文件汇总``：仅当仍有「一个 Word 拆成多张图片」的旧结果时生成，
      用来看同一文档里最差的那一张。整份合并判定的扫描不再多这一张表。

    Args:
        summary: 扫描汇总。
        fit_columns: 为真时按单元格内容调整列宽。默认开启。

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

    last_row = row_index - 1
    _finalize(sheet, last_row)
    if fit_columns:
        apply_fitted_widths(sheet, column_count=len(_HEADERS), last_row=last_row)

    if _has_split_docx_images(summary):
        _write_file_summary_sheet(
            workbook.create_sheet("按文件汇总"),
            summary,
            fit_columns=fit_columns,
        )

    buffer = io.BytesIO()
    try:
        workbook.save(buffer)
    except Exception as exc:  # noqa: BLE001
        logger.warning("生成 Excel 报告失败: {}", exc)
        raise ReportWriteError(f"生成报告失败：{exc}") from exc
    return buffer.getvalue()


def _write_header(sheet: Worksheet) -> None:
    """写表头：与信息表共用同一套底色、边框与居中样式。"""
    for column, title in enumerate(_HEADERS, start=1):
        cell = sheet.cell(row=1, column=column, value=title)
        cell.fill = HEADER_FILL
        cell.font = HEADER_FONT
        cell.alignment = CENTER_ALIGN
        cell.border = _BORDER
        sheet.column_dimensions[get_column_letter(column)].width = _COLUMN_WIDTHS[column - 1]
    sheet.row_dimensions[1].height = 22
    sheet.freeze_panes = "A2"


def _write_row(sheet: Worksheet, row: int, seq: int, result) -> None:  # noqa: ANN001
    status = result.status
    bg, fg = status_style(status)
    fill = PatternFill("solid", fgColor=bg)

    values = (
        seq,
        _display_path(result.path),
        result.source_label,
        status.value,
        result.expires_text,
        result.days_left_text,
        result.verdict.covered_months or "—",
        result.verdict.missing_months or "—",
        result.verdict.months_source or "—",
        result.verdict.reason,
        result.verdict.rule_name or "—",
        _snippet(result.ocr_text),
    )
    for column, value in enumerate(values, start=1):
        cell = sheet.cell(row=row, column=column, value=value)
        cell.border = _BORDER
        cell.fill = fill
        cell.font = Font(
            size=10,
            color=fg if column == _STATUS_COLUMN else "212121",
            bold=column == _STATUS_COLUMN,
        )
        cell.alignment = CENTER_ALIGN
    sheet.row_dimensions[row].height = CONTENT_ROW_HEIGHT


def _snippet(text: str, limit: int = _SNIPPET_LIMIT) -> str:
    flat = " ".join(str(text).split())
    return flat if len(flat) <= limit else flat[:limit] + "…"


def _display_path(path) -> str:  # noqa: ANN001
    """
    统一路径分隔符为 ``/``。

    具体实现在 :func:`fx_certscan.sheet_style.display_path`，两份报表共用，
    避免一处改了分隔符、另一处没改。
    """
    return display_path(path)


def _finalize(sheet: Worksheet, last_data_row: int) -> None:
    """设置自动筛选，范围覆盖表头到数据末行。"""
    if last_data_row >= 2:
        sheet.auto_filter.ref = f"A1:{get_column_letter(len(_HEADERS))}{last_data_row}"


def _has_split_docx_images(summary: ScanSummary) -> bool:
    """是否仍有按张展开的 Word 内嵌图片（整份合并判定的结果不算）。"""
    return any(item.from_docx and item.image_index for item in summary.results)


# --------------------------------------------------------------------------- #
# 按文件汇总（仅当一个 Word 被拆成多张图片时生成）
# --------------------------------------------------------------------------- #

_FILE_HEADERS: tuple[str, ...] = (
    "序号",
    "文件名",
    "类型",
    "图片数",
    "最差状态",
    "状态分布",
    "工作区内路径",
)

_FILE_WIDTHS: tuple[int, ...] = (6, 40, 12, 10, 14, 46, 60)

# 状态严重程度，用于在「最差状态」里挑出最需要注意的那一个。
_STATUS_SEVERITY: dict[CertStatus, int] = {
    CertStatus.EXPIRED: 100,
    CertStatus.NOT_QUALIFIED: 90,
    CertStatus.NEEDS_REVIEW: 80,
    CertStatus.URGENT: 70,
    CertStatus.ERROR: 60,
    CertStatus.UNRECOGNIZED: 50,
    CertStatus.VALID: 10,
    CertStatus.PERMANENT: 5,
}


def _write_file_summary_sheet(
    sheet: Worksheet,
    summary: ScanSummary,
    *,
    fit_columns: bool = True,
) -> None:
    """
    按文件聚合：一个 Word 文档占一行，列出图片数、最差状态与状态分布。

    「按图片」的明细表适合逐张核对；这张表适合回答「这个人/这个文件到底
    能不能用」—— 一份 Word 里 3 张证件只要有 1 张过期，整个文件就不可用。
    """
    header_fill = PatternFill("solid", fgColor="1976D2")
    header_font = Font(bold=True, color="FFFFFF", size=10)
    for column, title in enumerate(_FILE_HEADERS, start=1):
        cell = sheet.cell(row=1, column=column, value=title)
        cell.fill = header_fill
        cell.font = header_font
        cell.alignment = CENTER_ALIGN
        cell.border = _BORDER
        sheet.column_dimensions[get_column_letter(column)].width = _FILE_WIDTHS[column - 1]
    sheet.row_dimensions[1].height = 22
    sheet.freeze_panes = "A2"

    row = 2
    for seq, (label, results) in enumerate(_group_by_file(summary), start=1):
        worst = _worst_status(results)
        bg, fg = status_style(worst)
        values = (
            seq,
            label,
            "Word 文档" if any(r.from_docx for r in results) else "图片文件",
            len(results),
            worst.value,
            _status_distribution(results),
            _display_path(results[0].path),
        )
        for column, value in enumerate(values, start=1):
            cell = sheet.cell(row=row, column=column, value=value)
            cell.border = _BORDER
            if column == 5:
                cell.fill = PatternFill("solid", fgColor=bg)
                cell.font = Font(size=10, color=fg, bold=True)
            else:
                cell.font = Font(size=10, color="212121")
            cell.alignment = CENTER_ALIGN
        sheet.row_dimensions[row].height = CONTENT_ROW_HEIGHT
        row += 1

    last_row = row - 1
    if last_row >= 2:
        sheet.auto_filter.ref = f"A1:{get_column_letter(len(_FILE_HEADERS))}{last_row}"
    if fit_columns:
        apply_fitted_widths(sheet, column_count=len(_FILE_HEADERS), last_row=last_row)


def _group_by_file(summary: ScanSummary) -> list[tuple[str, list]]:  # noqa: ANN401
    """按文件归组，保持首次出现顺序；文件名取「文档名」或「图片文件名」。"""
    groups: dict[str, list] = {}
    for result in summary.results:
        label = result.doc_name if result.from_docx else result.filename
        groups.setdefault(label, []).append(result)
    return list(groups.items())


def _worst_status(results: list) -> CertStatus:  # noqa: ANN001
    """取一组结果中最需要注意的状态。"""
    return max(
        (r.status for r in results),
        key=lambda s: _STATUS_SEVERITY.get(s, 0),
    )


def _status_distribution(results: list) -> str:  # noqa: ANN001
    """``有效 2，已过期 1`` 形式的分布文案。"""
    counts: dict[CertStatus, int] = {}
    for result in results:
        counts[result.status] = counts.get(result.status, 0) + 1
    ordered = sorted(counts.items(), key=lambda kv: -_STATUS_SEVERITY.get(kv[0], 0))
    return "，".join(f"{status.value} {n}" for status, n in ordered)
