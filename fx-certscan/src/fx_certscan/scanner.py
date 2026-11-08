"""目录递归扫描：发现图片 → OCR → 规则判定 → 汇总。

本模块不碰界面，也不生成报告（交给 :mod:`fx_certscan.report`），
方便宿主在后台线程调用，并通过 ``progress`` / ``should_stop`` 回调驱动 UI。
"""

from __future__ import annotations

from collections.abc import Callable, Iterator, Sequence
from dataclasses import dataclass, field
from pathlib import Path

from loguru import logger

from fx_certscan.ocr import OcrEngine, is_supported_image, lines_from_paddle_rows
from fx_certscan.rules import RuleSet, evaluate
from fx_certscan.types import CertStatus, ImageScanResult, ScanSummary, Verdict

__all__ = [
    "DEFAULT_SKIP_DIR_NAMES",
    "ScanOptions",
    "iter_image_files",
    "scan_folder",
    "scan_one",
]


DEFAULT_SKIP_DIR_NAMES: frozenset[str] = frozenset({".fx-cache", ".git", "__pycache__"})
"""扫描时跳过的目录名（不含「回收站」，它按节点标记跳过，见宿主实现）。"""


@dataclass
class ScanOptions:
    """扫描参数。"""

    recursive: bool = True
    skip_dir_names: frozenset[str] = DEFAULT_SKIP_DIR_NAMES
    skip_dir_paths: frozenset[Path] = frozenset()
    """调用方额外指定要跳过的目录绝对路径（如回收站的真实落盘目录）。"""


def _should_skip_dir(path: Path, options: ScanOptions) -> bool:
    if path.name in options.skip_dir_names:
        return True
    if not options.skip_dir_paths:
        return False
    try:
        resolved = path.resolve()
    except OSError:
        return False
    return resolved in options.skip_dir_paths


def iter_image_files(root: Path, options: ScanOptions) -> Iterator[Path]:
    """
    按稳定顺序产出 ``root`` 下的图片文件。

    跳过隐藏目录、``options.skip_dir_names`` 中的目录，以及 ``skip_dir_paths``。
    """
    if not options.recursive:
        for entry in sorted(root.iterdir()):
            if entry.is_file() and is_supported_image(entry):
                yield entry
        return

    for entry in sorted(root.rglob("*")):
        if entry.is_dir():
            continue
        if not is_supported_image(entry):
            continue
        if _has_skipped_ancestor(entry, root, options):
            continue
        yield entry


def _has_skipped_ancestor(path: Path, root: Path, options: ScanOptions) -> bool:
    """判断文件是否位于被跳过的目录内（只看 ``root`` 以下的部分）。"""
    parent = path.parent
    while True:
        if _should_skip_dir(parent, options) or parent.name.startswith("."):
            return True
        if parent == root:
            return False
        next_parent = parent.parent
        if next_parent == parent:  # 已到盘符根
            return False
        parent = next_parent


def scan_one(
    path: Path,
    ocr: OcrEngine,
    rule_set: RuleSet,
    *,
    today=None,
) -> ImageScanResult:
    """
    扫描单张图片。任何异常都被收敛成 ``ERROR`` 结果，不中断整批。
    """
    try:
        data = path.read_bytes()
    except OSError as exc:
        return _error_result(path, f"读取文件失败：{exc}")

    try:
        raw_rows = ocr(data)
    except Exception as exc:  # noqa: BLE001
        logger.warning("OCR 失败: {} ({})", path, exc)
        return _error_result(path, f"OCR 失败：{type(exc).__name__}: {exc}")

    lines = lines_from_paddle_rows(raw_rows)
    flat = "".join(line.text for line in lines)

    if not lines:
        verdict = Verdict(
            status=CertStatus.UNRECOGNIZED,
            reason="OCR 未识别到文字，图片可能模糊、过小或不是证件照片。",
        )
        return ImageScanResult(
            path=path,
            filename=path.name,
            verdict=verdict,
            ocr_text="",
            line_count=0,
        )

    try:
        verdict = evaluate(lines, rule_set, today=today, extra_text=path.stem)
    except Exception as exc:  # noqa: BLE001
        logger.warning("有效期判定失败: {} ({})", path, exc)
        return ImageScanResult(
            path=path,
            filename=path.name,
            verdict=Verdict(
                status=CertStatus.ERROR,
                reason=f"判定失败：{type(exc).__name__}: {exc}",
            ),
            ocr_text=flat,
            line_count=len(lines),
            error=str(exc),
        )

    return ImageScanResult(
        path=path,
        filename=path.name,
        verdict=verdict,
        ocr_text=flat,
        line_count=len(lines),
    )


def _error_result(path: Path, message: str) -> ImageScanResult:
    return ImageScanResult(
        path=path,
        filename=path.name,
        verdict=Verdict(status=CertStatus.ERROR, reason=message),
        error=message,
    )


def scan_folder(
    root: Path,
    ocr: OcrEngine,
    rule_set: RuleSet,
    options: ScanOptions | None = None,
    *,
    today=None,
    progress: Callable[[int, int, str], None] | None = None,
    should_stop: Callable[[], bool] | None = None,
) -> ScanSummary:
    """
    扫描整个目录。

    Args:
        root: 待扫描目录。
        ocr: OCR 引擎（注入）。
        rule_set: 规则集合。
        options: 扫描选项（是否递归、跳过目录）。
        today: 计算基准日，默认系统日期。
        progress: ``(已完成, 总数, 当前文件名)`` 回调，用于进度条。
        should_stop: 返回 ``True`` 时尽快中断，已扫描结果保留。

    Returns:
        含逐张结果与是否被取消的 :class:`ScanSummary`。
    """
    opts = options or ScanOptions()
    files = sorted(iter_image_files(root, opts))
    total = len(files)
    summary = ScanSummary()

    if progress is not None:
        progress(0, total, f"共发现 {total} 张图片")

    for index, path in enumerate(files, start=1):
        if should_stop is not None and should_stop():
            summary.cancelled = True
            break
        result = scan_one(path, ocr, rule_set, today=today)
        summary.results.append(result)
        if progress is not None:
            progress(index, total, path.name)

    return summary
