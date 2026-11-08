"""证件图片有效期识别与判定。

本包只提供核心能力，不依赖 GUI：OCR 适配、日期抽取、规则求值、目录扫描与 Excel 报告。
宿主持有界面、后台任务与配置存储。
"""

from __future__ import annotations

from fx_certscan.dates import DateHit, extract_date_hits, pick_expiry_candidate
from fx_certscan.rules import (
    MatchMode,
    RuleSet,
    Strategy,
    ValidityRule,
    default_rules,
)
from fx_certscan.scanner import ScanOptions, ScanSummary, scan_folder
from fx_certscan.types import (
    CertStatus,
    ImageScanResult,
    OcrLine,
    Verdict,
)

__all__ = [
    "CertStatus",
    "DateHit",
    "ImageScanResult",
    "MatchMode",
    "OcrLine",
    "RuleSet",
    "ScanOptions",
    "ScanSummary",
    "Strategy",
    "ValidityRule",
    "Verdict",
    "default_rules",
    "extract_date_hits",
    "pick_expiry_candidate",
    "scan_folder",
]
