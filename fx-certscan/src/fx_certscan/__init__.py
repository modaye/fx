"""证件图片有效期识别与判定。

本包只提供核心能力，不依赖 GUI：OCR 适配、日期抽取、规则求值、目录扫描与 Excel 报告。
宿主持有界面、后台任务与配置存储。
"""

from __future__ import annotations

from fx_certscan.dates import DateHit, extract_date_hits, pick_expiry_candidate
from fx_certscan.payments import (
    DEFAULT_INCLUDE_CURRENT_MONTH,
    DEFAULT_PAYMENT_BASE,
    DEFAULT_REQUIRED_MONTHS,
    PaymentBase,
    PaymentCoverage,
    PaymentWindow,
    YearMonth,
    check_recent_payments,
    extract_payment_months,
    extract_print_month,
    months_before,
)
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
    "DEFAULT_INCLUDE_CURRENT_MONTH",
    "DEFAULT_PAYMENT_BASE",
    "DEFAULT_REQUIRED_MONTHS",
    "DateHit",
    "ImageScanResult",
    "MatchMode",
    "OcrLine",
    "PaymentBase",
    "PaymentCoverage",
    "PaymentWindow",
    "RuleSet",
    "ScanOptions",
    "ScanSummary",
    "Strategy",
    "ValidityRule",
    "Verdict",
    "YearMonth",
    "check_recent_payments",
    "default_rules",
    "extract_date_hits",
    "extract_payment_months",
    "extract_print_month",
    "months_before",
    "pick_expiry_candidate",
    "scan_folder",
]
