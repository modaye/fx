"""核心数据类型：OCR 行、日期命中、判定结论与单张图片的扫描结果。

这里的对象全部是不可变的「值对象」，便于在后台线程产生、主线程消费，
也便于测试时直接构造断言。
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import date
from enum import Enum
from pathlib import Path

__all__ = [
    "CertStatus",
    "ImageScanResult",
    "OcrLine",
    "Rect",
    "Verdict",
]


@dataclass(frozen=True, slots=True)
class Rect:
    """OCR 文本框的外接矩形，坐标系与图片像素一致。"""

    left: float
    top: float
    right: float
    bottom: float

    @property
    def center_y(self) -> float:
        return (self.top + self.bottom) / 2.0

    @property
    def height(self) -> float:
        return self.bottom - self.top

    def vertical_gap_to(self, other: Rect) -> float:
        """两个矩形的垂直间距；重叠时为 0（负数按 0 处理）。"""
        if self.bottom <= other.top:
            return other.top - self.bottom
        if other.bottom <= self.top:
            return self.top - other.bottom
        return 0.0


@dataclass(frozen=True, slots=True)
class OcrLine:
    """一行 OCR 结果。``text`` 已做全角转半角等归一化。"""

    text: str
    score: float
    rect: Rect

    def __str__(self) -> str:  # pragma: no cover - 仅调试用
        return f"{self.text!r}({self.score:.2f})"


class CertStatus(Enum):
    """单张图片的最终结论。"""

    EXPIRED = "已过期"
    URGENT = "即将过期"
    VALID = "有效"
    PERMANENT = "永久有效"
    UNRECOGNIZED = "未识别"
    ERROR = "识别失败"

    @property
    def is_bad(self) -> bool:
        """需要用户关注的状态。"""
        return self in (CertStatus.EXPIRED, CertStatus.URGENT)


@dataclass(frozen=True, slots=True)
class Verdict:
    """规则求值结果，解释「为什么得出这个结论」。"""

    status: CertStatus
    expires_on: date | None = None
    days_left: int | None = None
    reason: str = ""
    """面向用户的一句话依据，例如「命中规则『质量检查员』，发证日 + 5 年」。"""

    rule_name: str = ""
    """命中的规则名；未命中任何规则时为空串。"""

    source_text: str = ""
    """用于判定的关键文本片段（OCR 原文），便于人工复核。"""


@dataclass
class ImageScanResult:
    """一张图片的扫描结果。"""

    path: Path
    filename: str
    verdict: Verdict
    ocr_text: str = ""
    """拼接后的 OCR 全文，便于排查。"""

    line_count: int = 0
    error: str = ""

    @property
    def status(self) -> CertStatus:
        return self.verdict.status

    @property
    def expires_text(self) -> str:
        d = self.verdict.expires_on
        return d.isoformat() if d is not None else "—"

    @property
    def days_left_text(self) -> str:
        n = self.verdict.days_left
        return "—" if n is None else str(n)


@dataclass
class ScanSummary:
    """整批扫描的汇总。"""

    results: list[ImageScanResult] = field(default_factory=list)
    report_path: Path | None = None
    cancelled: bool = False

    def count(self, status: CertStatus) -> int:
        return sum(1 for r in self.results if r.status is status)

    @property
    def total(self) -> int:
        return len(self.results)

    @property
    def bad_count(self) -> int:
        """过期 + 即将过期的张数。"""
        return sum(1 for r in self.results if r.status.is_bad)
