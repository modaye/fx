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
    def center_x(self) -> float:
        return (self.left + self.right) / 2.0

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
    NOT_QUALIFIED = "不合格"
    """规则可判定但不满足：如社保缴费记录未覆盖最近三个月。"""

    NEEDS_REVIEW = "待核对"
    """命中规则却缺少判定所需的数据（如找不到缴费月份），必须人工复核。"""

    UNRECOGNIZED = "未识别"
    ERROR = "识别失败"

    @property
    def is_bad(self) -> bool:
        """需要用户关注的状态。"""
        return self in (
            CertStatus.EXPIRED,
            CertStatus.URGENT,
            CertStatus.NOT_QUALIFIED,
            CertStatus.NEEDS_REVIEW,
        )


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

    covered_months: str = ""
    """识别到的缴费月份，多项用顿号连接。非缴费类结论为空串。"""

    missing_months: str = ""
    """窗口内缺失的月份。缴费已覆盖时为「无」。"""

    months_source: str = ""
    """缴费月份的来源，例如「Word表格列」「图片OCR」「全文泛匹配」。"""

    configured_period: str = ""
    """
    命中期限类规则时，「有效期限」列应写的文字。

    质检员规则配成「发证日 + 3 年」时为 ``3年``，永久有效为 ``长期``。
    空串表示这一列仍用证件上抽到的原文，不拿规则覆盖。
    """


@dataclass
class ImageScanResult:
    """一张图片的扫描结果。

    图片可能来自两种情况：工作区里的独立图片文件，或 Word 文档内嵌的图片。
    后者用 :attr:`doc_name` / :attr:`image_index` / :attr:`image_total` 标注来源，
    报告与任务中心据此区分「一个文件一张图」与「一个文件多张图」。
    """

    path: Path
    filename: str
    verdict: Verdict
    ocr_text: str = ""
    """拼接后的 OCR 全文，便于排查。"""

    line_count: int = 0
    error: str = ""

    doc_name: str = ""
    """图片所在 Word 文档名；独立图片文件时为空串。"""

    image_index: int = 0
    """Word 内图片序号（1 基）；独立图片为 0。"""

    image_total: int = 0
    """Word 内图片总数；独立图片为 0。"""

    @property
    def status(self) -> CertStatus:
        return self.verdict.status

    @property
    def from_docx(self) -> bool:
        """是否取自 Word 文档内嵌图片。"""
        return bool(self.doc_name)

    @property
    def image_label(self) -> str:
        """``图片 2/3`` 形式的标识。整份 Word 或独立图片为空串。"""
        if not self.from_docx:
            return ""
        if self.image_index and self.image_total:
            return f"图片 {self.image_index}/{self.image_total}"
        return ""

    @property
    def item_label(self) -> str:
        """报告里标识「这一行是什么」的文本（文件名 / 文档名 + 图片序号）。"""
        if not self.from_docx:
            return self.filename
        label = self.image_label
        return f"{self.doc_name} [{label}]" if label else self.doc_name

    @property
    def source_label(self) -> str:
        """报告「来源」列：独立图片、整份 Word，或仍按张展开的内嵌图片。"""
        if not self.from_docx:
            return "图片文件"
        if self.image_index:
            return "Word 内嵌"
        return "Word 文档"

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

    duplicate_skipped: int = 0
    """因内容完全相同被跳过的图片数（如证件既存图片又插进 Word）。"""

    def count(self, status: CertStatus) -> int:
        return sum(1 for r in self.results if r.status is status)

    @property
    def total(self) -> int:
        return len(self.results)

    @property
    def bad_count(self) -> int:
        """需要关注（过期 / 临期 / 不合格 / 待核对）的张数。"""
        return sum(1 for r in self.results if r.status.is_bad)

    @property
    def docx_image_count(self) -> int:
        """来自 Word 文档内嵌图片的张数。"""
        return sum(1 for r in self.results if r.from_docx)

    @property
    def docx_file_count(self) -> int:
        """含内嵌图片的 Word 文档个数（去重）。"""
        return len({r.doc_name for r in self.results if r.from_docx})

    @property
    def image_file_count(self) -> int:
        """独立图片文件的张数。"""
        return sum(1 for r in self.results if not r.from_docx)
