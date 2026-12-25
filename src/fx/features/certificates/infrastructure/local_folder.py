"""对本机文件夹做证件有效期检查或信息提取。

导航面板上的两个入口不经过工作区：用户选一个磁盘目录，扫描结果写到
该目录同级的「证件扫描结果」文件夹。图片和 Word 的判定、抽字段与工作区
扫描共用同一套函数。
"""

from __future__ import annotations

from collections.abc import Callable, Mapping
from datetime import date, datetime
from pathlib import Path

from loguru import logger

from fx.features.certificates.infrastructure.export_options import cert_extract_fit_columns, cert_scan_fit_columns
from fx.features.certificates.domain.info_extract_result import CertInfoExtractResult, CertInfoFile
from fx.features.certificates.application.scan import document_lines, is_supported_docx, judge_docx_bytes
from fx.features.certificates.domain.scan_result import CertScanTaskResult
from fx_certscan.cert_profile import CertProfile, ProfileSet
from fx_certscan.fields import FieldSpec, extract_fields
from fx_certscan.info_report import InfoRow, group_rows_by_profile, write_info_workbook
from fx_certscan.ocr import is_supported_image, lines_from_paddle_rows
from fx_certscan.report import RESULT_FOLDER_NAME, default_report_path, result_directory, write_report
from fx_certscan.rules import RuleSet, evaluate
from fx_certscan.scanner import scan_one
from fx_certscan.sheet_style import display_path
from fx_certscan.types import CertStatus, ImageScanResult, OcrLine, ScanSummary, Verdict

__all__ = ["extract_local_folder", "scan_local_folder"]


_SKIP_DIR_NAMES = frozenset(
    {
        RESULT_FOLDER_NAME,
        ".git",
        ".fx-cache",
        "__pycache__",
    }
)


def scan_local_folder(
    folder: Path,
    rule_set: RuleSet,
    *,
    ocr: Callable[[bytes], list[dict]],
    today: date | None = None,
    include_docx: bool = True,
    progress: Callable[[int, int, str], None] | None = None,
    should_stop: Callable[[], bool] | None = None,
) -> CertScanTaskResult:
    """
    扫描本机目录并写出有效期 Excel。

    Returns:
        与工作区扫描相同的结果对象。报告路径在 ``report_display_path``，
        没有工作区节点 id。
    """
    files = _iter_materials(folder, include_docx=include_docx)
    result = CertScanTaskResult(total=len(files), folder_display_path=str(folder))
    result.docx_file_count = sum(1 for path in files if is_supported_docx(path))
    if not files:
        return result
    if progress is not None:
        progress(0, len(files), f"共发现 {len(files)} 项")

    summary = ScanSummary()
    for index, path in enumerate(files, start=1):
        if should_stop is not None and should_stop():
            result.cancelled = True
            summary.cancelled = True
            break
        shown = display_path(path)
        if is_supported_docx(path):
            scan = _judge_docx_file(path, rule_set, ocr, today, shown)
        else:
            scan = scan_one(path, ocr, rule_set, today=today)
            scan.path = Path(shown)
        summary.results.append(scan)
        _count(result, scan, shown)
        if progress is not None:
            progress(index, len(files), path.name)

    if summary.results:
        output = default_report_path(folder)
        try:
            write_report(summary, output, fit_columns=cert_scan_fit_columns())
        except Exception as exc:  # noqa: BLE001 - 报告失败不影响已经扫完的计数
            logger.warning("写入本机有效期报告失败: {} ({})", output, exc)
        else:
            result.report_display_path = str(output)
            result.report_local_path = output
    return result


def extract_local_folder(
    folder: Path,
    *,
    ocr: Callable[[bytes], list[dict]],
    profiles: ProfileSet,
    rule_set: RuleSet | None = None,
    field_registry: Mapping[str, FieldSpec] | None = None,
    today: date | None = None,
    include_docx: bool = True,
    progress: Callable[[int, int, str], None] | None = None,
    should_stop: Callable[[], bool] | None = None,
    stamp: str | None = None,
) -> CertInfoExtractResult:
    """
    对本机目录提取证件信息，一类证件一个 Excel，写到「证件扫描结果」。
    """
    files = _iter_materials(folder, include_docx=include_docx)
    result = CertInfoExtractResult(total=len(files), folder_display_path=str(folder))
    if not files:
        return result
    if progress is not None:
        progress(0, len(files), f"共发现 {len(files)} 项")

    rows: list[InfoRow] = []
    for index, path in enumerate(files, start=1):
        if should_stop is not None and should_stop():
            result.cancelled = True
            break
        row = _extract_file(
            path,
            profiles=profiles,
            rule_set=rule_set,
            field_registry=field_registry,
            ocr=ocr,
            today=today,
            result=result,
        )
        if row is not None:
            rows.append(row)
        result.processed += 1
        if progress is not None:
            progress(index, len(files), path.name)

    _write_local_books(folder, rows, profiles, result, stamp=stamp or "")
    return result


def _iter_materials(folder: Path, *, include_docx: bool) -> list[Path]:
    """按名称顺序收集图片和（可选）Word。跳过结果目录和隐藏目录。"""
    if not folder.is_dir():
        return []
    found: list[Path] = []
    for path in sorted(folder.rglob("*")):
        if not path.is_file():
            continue
        if _skipped(path, folder):
            continue
        if is_supported_image(path) or (include_docx and is_supported_docx(path)):
            found.append(path)
    return found


def _skipped(path: Path, root: Path) -> bool:
    """文件是否落在应跳过的目录里（只看根目录以下的祖先）。"""
    current = path.parent
    while True:
        if current == root:
            return False
        if current.name in _SKIP_DIR_NAMES or current.name.startswith("."):
            return True
        parent = current.parent
        if parent == current:
            return False
        current = parent


def _judge_docx_file(
    path: Path,
    rule_set: RuleSet,
    ocr: Callable[[bytes], list[dict]],
    today: date | None,
    shown: str,
) -> ImageScanResult:
    try:
        payload = path.read_bytes()
    except OSError as exc:
        return ImageScanResult(
            path=Path(shown),
            filename=path.name,
            verdict=Verdict(status=CertStatus.ERROR, reason=f"读取失败：{exc}"),
            error=str(exc),
            doc_name=path.name,
        )
    return judge_docx_bytes(
        payload,
        filename=path.name,
        display_path=shown,
        rule_set=rule_set,
        ocr=ocr,
        today=today,
    )


def _count(result: CertScanTaskResult, scan: ImageScanResult, shown: str) -> None:
    """把一条结论计入汇总。本机文件没有工作区节点，明细里的节点 id 留空。"""
    result.processed += 1
    status = scan.status
    if status is CertStatus.EXPIRED:
        result.expired_count += 1
    elif status is CertStatus.URGENT:
        result.urgent_count += 1
    elif status is CertStatus.VALID:
        result.valid_count += 1
    elif status is CertStatus.PERMANENT:
        result.permanent_count += 1
    elif status is CertStatus.NOT_QUALIFIED:
        result.not_qualified_count += 1
    elif status is CertStatus.NEEDS_REVIEW:
        result.needs_review_count += 1
    elif status is CertStatus.UNRECOGNIZED:
        result.unrecognized_count += 1
    else:
        result.error_count += 1
    if not status.is_bad:
        return
    result.row_details.append((len(result.row_details), status.value, f"{shown} — {scan.verdict.reason}"))
    result.row_detail_node_ids.append(None)


def _extract_file(
    path: Path,
    *,
    profiles: ProfileSet,
    rule_set: RuleSet | None,
    field_registry: Mapping[str, FieldSpec] | None,
    ocr: Callable[[bytes], list[dict]],
    today: date | None,
    result: CertInfoExtractResult,
) -> InfoRow | None:
    shown = display_path(path)
    lines, image_texts, pay_months = _read_lines(path, ocr, result)
    if lines is None:
        return None
    if not lines:
        result.unrecognized_count += 1
        result.add_detail(None, "未识别", f"{shown} — OCR 未识别到任何文字。")
        return None

    text = "\n".join(line.text for line in lines)
    profile = profiles.classify(text)
    fields = extract_fields(lines, keys=profile.field_keys, registry=field_registry)
    verdict = _evaluate(lines, rule_set, path, today, pay_months, image_texts, result, shown)
    if not fields.has_any():
        result.empty_count += 1
        result.add_detail(
            None,
            profile.name,
            f"{shown} — 归属于「{profile.name}」，但一个字段都没抽到，请人工核对。",
        )
    else:
        result.extracted += 1
        if verdict is not None and verdict.status.is_bad:
            result.add_detail(
                None,
                profile.name,
                f"{shown} — {verdict.status.value}：{verdict.reason}",
            )
    return _info_row(profile, fields, verdict, shown, path.name)


def _read_lines(
    path: Path,
    ocr: Callable[[bytes], list[dict]],
    result: CertInfoExtractResult,
) -> tuple[list[OcrLine] | None, list[str], tuple]:
    try:
        payload = path.read_bytes()
    except OSError as exc:
        result.error_count += 1
        result.add_detail(None, "-", f"{path.name} — 读取文件失败：{exc}")
        return None, [], ()
    if is_supported_docx(path):
        lines, texts, months = document_lines(payload, path.name, ocr)
        return lines, texts, months
    try:
        rows = ocr(payload)
    except Exception as exc:  # noqa: BLE001 - 单张失败不能中断整批
        logger.warning("本机证件 OCR 失败: {} ({})", path, exc)
        result.error_count += 1
        result.add_detail(None, "-", f"{path.name} — OCR 失败：{exc}")
        return None, [], ()
    lines = lines_from_paddle_rows(rows)
    return lines, ["\n".join(line.text for line in lines)], ()


def _evaluate(
    lines: list[OcrLine],
    rule_set: RuleSet | None,
    path: Path,
    today: date | None,
    pay_months: tuple,
    image_texts: list[str],
    result: CertInfoExtractResult,
    shown: str,
) -> Verdict | None:
    if rule_set is None:
        return None
    try:
        return evaluate(
            lines,
            rule_set,
            today=today,
            extra_text=path.stem,
            structured_months=pay_months or None,
            image_texts=image_texts or None,
        )
    except Exception as exc:  # noqa: BLE001
        logger.warning("本机信息提取时判定有效期失败: {} ({})", path.name, exc)
        result.add_detail(None, "-", f"{shown} — 有效期判定失败，状态列留空：{exc}")
        return None


def _info_row(
    profile: CertProfile,
    fields,
    verdict: Verdict | None,
    shown: str,
    source_name: str,
) -> InfoRow:
    return InfoRow.from_verdict(
        profile_key=profile.key,
        values=fields.values,
        verdict=verdict,
        source_path=shown,
        source_name=source_name,
    )


def _write_local_books(
    folder: Path,
    rows: list[InfoRow],
    profiles: ProfileSet,
    result: CertInfoExtractResult,
    *,
    stamp: str,
) -> None:
    if not rows:
        return
    sheets = group_rows_by_profile(rows, profiles)
    if not sheets:
        return
    directory = result_directory(folder)
    try:
        directory.mkdir(parents=True, exist_ok=True)
    except OSError as exc:
        logger.warning("创建本机结果目录失败: {} ({})", directory, exc)
        result.add_detail(None, "-", f"无法创建「{directory}」：{exc}")
        return
    result.output_location = str(directory)
    used_stamp = stamp or datetime.now().strftime("%Y%m%d_%H%M%S")
    for sheet in sheets:
        if not sheet.rows:
            continue
        name = sheet.file_name(stamp=used_stamp)
        target = directory / name
        try:
            target.write_bytes(write_info_workbook(sheet, fit_columns=cert_extract_fit_columns()))
        except Exception as exc:  # noqa: BLE001
            logger.warning("写入本机信息表失败: {} ({})", target, exc)
            result.add_detail(None, sheet.profile.name, f"写入「{name}」失败：{exc}")
            continue
        result.info_files.append(
            CertInfoFile(
                type_name=sheet.profile.name,
                file_name=str(target),
                node_id="",
                row_count=sheet.row_count,
            )
        )
