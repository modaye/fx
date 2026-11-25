"""缴费月份抽取与「近 N 个月连续缴费」判定。

社保参保证明的业务口径是「最近 N 个月有缴纳记录」，而不是「今天 + 90 天」
（后者对任何一份证明都会算成有效）。窗口由两个互相独立的轴决定，各取一个值：

- 基准月 :class:`PaymentBase`：扫描当天，或证明上的打印/开具日期（没有则退回当天）；
- 是否包含基准月当月：``include_current``。

默认 **基准是扫描当天，且不包含当月**：当月社保通常尚未入账，把当月算进
窗口会让一份正常证明被误判成缺缴（历史上「不包含本月」被实现成包含，
是使用方明确反馈要修的缺陷）。

:class:`PaymentWindow` 保留为四选一的兼容枚举：旧配置文件存的是这四个值，
拆成两个轴后仍能无损还原，见 :meth:`PaymentWindow.to_parts`。
"""

from __future__ import annotations

import re
from collections.abc import Iterable, Sequence
from dataclasses import dataclass
from datetime import date
from enum import Enum

__all__ = [
    "DEFAULT_INCLUDE_CURRENT_MONTH",
    "DEFAULT_PAYMENT_BASE",
    "DEFAULT_REQUIRED_MONTHS",
    "MONTHS_SOURCE_IMAGE",
    "MONTHS_SOURCE_TABLE",
    "MONTHS_SOURCE_TEXT",
    "PaymentBase",
    "PaymentCoverage",
    "PaymentWindow",
    "YearMonth",
    "check_recent_payments",
    "collect_payment_months",
    "extract_payment_months",
    "extract_print_month",
    "months_before",
    "required_window",
]


DEFAULT_REQUIRED_MONTHS = 3
"""默认要求覆盖最近 3 个月的缴费记录。"""


class PaymentBase(str, Enum):
    """
    「近 N 个月」的基准月。与「是否包含当月」是两个独立的轴。

    ``TODAY``
        扫描当天所在月。多数场景用它。
    ``PRINT_MONTH``
        证明上的打印 / 开具日期所在月；没有该日期时退回扫描当天。
    """

    TODAY = "today"
    """扫描当天所在月。"""

    PRINT_MONTH = "print_month"
    """证明上的打印 / 开具日期所在月；缺失时退回扫描当天。"""

    @property
    def uses_print_date(self) -> bool:
        """基准月是否取自证明上的打印 / 开具日期。"""
        return self is PaymentBase.PRINT_MONTH


DEFAULT_PAYMENT_BASE = PaymentBase.TODAY
"""默认基准月：扫描当天。"""

DEFAULT_INCLUDE_CURRENT_MONTH = False
"""
默认不包含基准月当月。

当月社保通常尚未入账；把当月算进窗口会把正常证明判成缺缴。
需要「覆盖到本月」时由用户在规则里显式勾选。
"""

MAX_REQUIRED_MONTHS = 24
"""规则里允许配置的月数上限，防止误填导致永远不满足。"""

MONTHS_SOURCE_TABLE = "Word表格列"
"""缴费月份来自 Word 表格里被表头点名的那一列。"""

MONTHS_SOURCE_IMAGE = "图片OCR"
"""缴费月份来自图片（或 Word 内嵌图片）的 OCR 文本。"""

MONTHS_SOURCE_TEXT = "全文泛匹配"
"""表格列和图片都没抽出月份时，从全文里兜底抽取。"""


class PaymentWindow(str, Enum):
    """
    「近 N 个月」的四种互斥口径（**兼容旧配置**）。

    新代码请直接用 :class:`PaymentBase` + ``include_current`` 两个轴表达，
    这里只为读写旧规则文件而保留。四个取值恰好覆盖「基准月 × 是否含当月」
    的全部组合，因此可以无损互转，见 :meth:`to_parts` / :meth:`from_parts`。
    """

    TODAY_INCLUDING = "today_including"
    """从扫描当天所在月起，向前共 N 个月，含当月。"""

    TODAY_EXCLUDING = "today_excluding"
    """扫描当天之前的 N 个月，不含当月。"""

    PRINT_INCLUDING = "print_including"
    """从证明上的打印/开具月起，向前共 N 个月，含该月。没有打印日期时改用当天。"""

    PRINT_EXCLUDING = "print_excluding"
    """打印/开具月之前的 N 个月，不含该月。当月社保通常尚未入账时用这个。"""

    @property
    def uses_print_date(self) -> bool:
        """基准月是否优先取证明上的打印/开具日期。"""
        return self in (PaymentWindow.PRINT_INCLUDING, PaymentWindow.PRINT_EXCLUDING)

    @property
    def include_current(self) -> bool:
        """窗口是否包含基准月本身。"""
        return self in (PaymentWindow.TODAY_INCLUDING, PaymentWindow.PRINT_INCLUDING)

    @property
    def base(self) -> PaymentBase:
        """该口径对应的基准月。"""
        return PaymentBase.PRINT_MONTH if self.uses_print_date else PaymentBase.TODAY

    def to_parts(self) -> tuple[PaymentBase, bool]:
        """拆成 ``(基准月, 是否含当月)``，供新字段写入。"""
        return self.base, self.include_current

    @classmethod
    def from_parts(cls, base: PaymentBase, include_current: bool) -> PaymentWindow:
        """由两个轴还原成旧口径，供兼容字段写入。"""
        if base.uses_print_date:
            return cls.PRINT_INCLUDING if include_current else cls.PRINT_EXCLUDING
        return cls.TODAY_INCLUDING if include_current else cls.TODAY_EXCLUDING



# 6 位连写（202609）、带分隔（2026-09 / 2026/09 / 2026.09）都接受。
# 末尾不允许再跟数字或分隔符，避免把「2026-10-10」这类完整日期当成月份。
_MONTH_RE = re.compile(r"(?<!\d)(20\d{2})\s*[-/．.]?\s*(0[1-9]|1[0-2])(?![\d\-/．.])")

# 金额紧贴月份的情况（如「1835.04202609」）：OCR 偶尔把金额与月份并成一格。
# 只在这种粘连形态下剔除金额，避免误伤「2026.09」这类合法的带分隔月份写法。
_AMOUNT_GLUED_TO_MONTH_RE = re.compile(
    r"(?<![\d.])\d{1,6}\.\d{2}(?=20\d{2}(?:0[1-9]|1[0-2])(?!\d))"
)

# 「2026年9月」「2026年09月」。后面紧跟数字（2026年10月10日）的不当成缴费月。
_CN_MONTH_RE = re.compile(
    r"(?<!\d)(20\d{2})\s*年\s*(0?[1-9]|1[0-2])\s*月(?!\d)"
)

# 含这些字的行多半是有效期、截止日期，不是缴费明细。
_NON_PAYMENT_LINE_RE = re.compile(r"有效|截止|期限")

# 「打印时间：2026年10月10日」——基准月来源。
_PRINT_MONTH_RE = re.compile(
    r"(?:打印时间|打印日期|开具日期|出具日期|开立日期|查询时间|生成时间|凭证日期|填发日期)"
    r"[^\d]{0,12}(20\d{2})\s*[年\-/．.]\s*(\d{1,2})"
)

_PRINT_KEYWORDS: tuple[str, ...] = (
    "打印时间",
    "打印日期",
    "开具日期",
    "出具日期",
    "开立日期",
    "查询时间",
    "生成时间",
    "凭证日期",
    "填发日期",
)


@dataclass(frozen=True, order=True, slots=True)
class YearMonth:
    """年月（不含日），用于表达缴费月份。"""

    year: int
    month: int

    def __post_init__(self) -> None:
        if not (1 <= self.month <= 12):
            raise ValueError(f"月份超出范围：{self.month}")

    @property
    def code(self) -> str:
        """``202609`` 形式的编号，便于与 OCR 文本对照。"""
        return f"{self.year:04d}{self.month:02d}"

    def shift(self, months: int) -> YearMonth:
        """按月平移，``months`` 可为负。"""
        total = self.year * 12 + (self.month - 1) + months
        return YearMonth(total // 12, total % 12 + 1)

    @classmethod
    def of(cls, value: date) -> YearMonth:
        """取某个日期所在的年月。"""
        return cls(value.year, value.month)

    def __str__(self) -> str:
        return f"{self.year:04d}-{self.month:02d}"


@dataclass(frozen=True, slots=True)
class PaymentCoverage:
    """一次「近 N 个月缴费记录」的核对结果。"""

    base_month: YearMonth
    """基准月：打印/开具日期所在月，或调用方给出的今天。"""

    required: tuple[YearMonth, ...]
    """要求覆盖的月份窗口（按时间正序）。"""

    present: tuple[YearMonth, ...]
    """窗口内确实有记录的月份。"""

    missing: tuple[YearMonth, ...]
    """窗口内缺失记录的月份（按时间正序）。"""

    latest_recorded: YearMonth | None
    """全文中识别到的最新缴费月份；无任何记录时为 ``None``。"""

    found: tuple[YearMonth, ...] = ()
    """识别到的全部缴费月份（按时间正序），不限于窗口内。"""

    source: str = ""
    """月份来源说明，例如「Word表格列」「图片OCR」「全文泛匹配」。"""

    base: PaymentBase = DEFAULT_PAYMENT_BASE
    """基准月的来源轴（今天 / 打印月），用于把口径写进判定依据。"""

    include_current: bool = DEFAULT_INCLUDE_CURRENT_MONTH
    """窗口是否包含基准月当月，用于把口径写进判定依据。"""

    @property
    def satisfied(self) -> bool:
        return not self.missing

    def window_label(self) -> str:
        """口径的人话说明，例如「基准：打印/开具月，不含当月」。"""
        base_text = "打印/开具月" if self.base.uses_print_date else "扫描当天所在月"
        contains = "包含当月" if self.include_current else "不含当月"
        return f"基准：{base_text}，{contains}"

    def describe(self) -> str:
        """面向用户的一句话结论，直接进「判定依据」列。"""
        window = "、".join(str(m) for m in self.required)
        latest = str(self.latest_recorded) if self.latest_recorded else "无"
        head = f"要求近 {len(self.required)} 个月（{window}；{self.window_label()}）"
        if self.satisfied:
            return f"{head}均有缴费记录，已全部覆盖，最新记录 {latest}。"
        missing = "、".join(str(m) for m in self.missing)
        return f"{head}均有缴费记录，缺少 {missing}，最新记录 {latest}。"



def _coerce_required(required_months: int) -> int:
    """把配置的月数收敛到合理区间。"""
    try:
        value = int(required_months)
    except (TypeError, ValueError):
        return DEFAULT_REQUIRED_MONTHS
    if value < 1:
        return DEFAULT_REQUIRED_MONTHS
    return min(value, MAX_REQUIRED_MONTHS)


def months_before(base: YearMonth, count: int) -> tuple[YearMonth, ...]:
    """
    返回 ``base`` 之前的 ``count`` 个连续月份（按时间正序，不含 ``base``）。

    例：``base=2026-10, count=3`` → ``(2026-07, 2026-08, 2026-09)``。
    """
    n = _coerce_required(count)
    return tuple(base.shift(-offset) for offset in range(n, 0, -1))


def required_window(
    base: YearMonth,
    count: int,
    *,
    include_current: bool = False,
) -> tuple[YearMonth, ...]:
    """
    要求覆盖的月份窗口，按时间正序。

    ``include_current=False`` 时不含基准月（``months_before``）。
    ``include_current=True`` 时窗口以基准月结尾。
    例：``base=2026-11, count=3, include_current=True`` → ``(2026-09, 2026-10, 2026-11)``。
    """
    n = _coerce_required(count)
    if include_current:
        return tuple(base.shift(-offset) for offset in range(n - 1, -1, -1))
    return months_before(base, n)


def extract_payment_months(text: str) -> list[YearMonth]:
    """
    抽取文本中出现的所有缴费月份，按出现顺序去重。

    只认 ``20xx`` 开头的年月，因此身份证号、缴费基数等数字不会误入；
    OCR 常见的粘连字符（如 ``202608K``）不影响识别。
    """
    source = _AMOUNT_GLUED_TO_MONTH_RE.sub(" ", text or "")
    out: list[YearMonth] = []
    seen: set[YearMonth] = set()
    for pattern in (_MONTH_RE, _CN_MONTH_RE):
        for match in pattern.finditer(source):
            ym = YearMonth(int(match.group(1)), int(match.group(2)))
            if ym in seen:
                continue
            seen.add(ym)
            out.append(ym)
    return out


def extract_print_month(text: str) -> YearMonth | None:
    """
    抽取「打印时间 / 开具日期」所在月。

    这是判断「最近三个月」最可靠的基准：证明上记录的月份天然滞后于打印月，
    若用系统日期作基准，跨月打开旧文件时会莫名其妙地判为缺缴。
    """
    source = text or ""
    match = _PRINT_MONTH_RE.search(source)
    if match is None:
        return None
    month = int(match.group(2))
    if not 1 <= month <= 12:
        return None
    return YearMonth(int(match.group(1)), month)


def _append_unique(target: list[YearMonth], seen: set[YearMonth], months: Iterable[YearMonth]) -> None:
    """按出现顺序并入月份，已有的不再重复。"""
    for ym in months:
        if ym in seen:
            continue
        seen.add(ym)
        target.append(ym)


def _months_skipping_validity_lines(text: str) -> list[YearMonth]:
    """
    从自由文本抽缴费月份，跳过含「有效 / 截止 / 期限」的行。

    这些行上的日期是证件有效期或打印说明，不是缴费明细。
    """
    found: list[YearMonth] = []
    seen: set[YearMonth] = set()
    for line in (text or "").splitlines() or [""]:
        if _NON_PAYMENT_LINE_RE.search(line):
            continue
        _append_unique(found, seen, extract_payment_months(line))
    return found


def collect_payment_months(
    text: str,
    *,
    structured_months: Iterable[YearMonth] | None = None,
    image_texts: Sequence[str] | None = None,
) -> tuple[tuple[YearMonth, ...], str]:
    """
    按优先级收集缴费月份，并给出来源说明。

    优先级与使用者脚本一致：Word 表格中的缴费月份列，其次图片 OCR，
    两者都没有时才对全文做泛匹配。表格列非空时，来源记为「Word表格列」，
    即使同时又并入了图片里读到的月份。

    Returns:
        ``(月份, 来源)``。一个月份都没有时来源为空串。
    """
    from_table: list[YearMonth] = []
    seen: set[YearMonth] = set()
    _append_unique(from_table, seen, structured_months or ())

    from_images: list[YearMonth] = []
    for chunk in image_texts or ():
        _append_unique(from_images, seen, _months_skipping_validity_lines(chunk))

    if from_table or from_images:
        source = MONTHS_SOURCE_TABLE if from_table else MONTHS_SOURCE_IMAGE
        return tuple(from_table + from_images), source

    generic = _months_skipping_validity_lines(text)
    if generic:
        return tuple(generic), MONTHS_SOURCE_TEXT
    return (), ""


def resolve_payment_base(
    base: PaymentBase,
    text: str,
    today: date,
) -> YearMonth:
    """按基准月轴确定基准月。打印日期缺失时退回扫描当天。"""
    if base.uses_print_date:
        return extract_print_month(text) or YearMonth.of(today)
    return YearMonth.of(today)


def check_recent_payments(
    text: str,
    *,
    today: date,
    required_months: int = DEFAULT_REQUIRED_MONTHS,
    base: PaymentBase = DEFAULT_PAYMENT_BASE,
    include_current: bool = DEFAULT_INCLUDE_CURRENT_MONTH,
    window: PaymentWindow | None = None,
    structured_months: Iterable[YearMonth] | None = None,
    image_texts: Sequence[str] | None = None,
) -> PaymentCoverage | None:
    """
    核对「最近 N 个月是否有缴费记录」。

    Args:
        text: 已归一化的证件全文（含正文、表格单元格与图片 OCR）。
        today: 扫描当天。``TODAY`` 基准直接用它；``PRINT_MONTH`` 只在没有打印日期时用它。
        required_months: 要求覆盖的月数。
        base: 基准月轴，默认扫描当天。
        include_current: 是否把基准月当月算进窗口，默认不包含。
        window: 兼容旧调用的四选一口径。**给出时以它为准**，
            覆盖 ``base`` / ``include_current``，避免新旧两套参数打架。
        structured_months: Word 表格缴费月份列里已经抽好的月份。
        image_texts: 图片 OCR 文本。与全文分开传入，才能标出来源优先级。

    Returns:
        核对结果；完全没有缴费月份时返回 ``None``，由调用方判为待核对。
        不能把「没读出来」悄悄当成「缺缴」或「已缴清」。
    """
    if window is not None:
        base, include_current = window.to_parts()

    found, source = collect_payment_months(
        text,
        structured_months=structured_months,
        image_texts=image_texts,
    )
    if not found:
        return None

    base_month = resolve_payment_base(base, text, today)
    required = required_window(base_month, required_months, include_current=include_current)
    available = set(found)
    present = tuple(month for month in required if month in available)
    missing = tuple(month for month in required if month not in available)
    return PaymentCoverage(
        base_month=base_month,
        required=required,
        present=present,
        missing=missing,
        latest_recorded=max(found),
        found=tuple(sorted(found)),
        source=source,
        base=base,
        include_current=include_current,
    )



def mentions_payment_section(text: str) -> bool:
    """文本是否出现「缴费月份」类表头（用于给出更准确的未识别提示）。"""
    return any(keyword in (text or "") for keyword in ("缴费月份", "缴费月", "费款所属期", "所属期"))


def mentions_print_date(text: str) -> bool:
    """文本是否出现打印/开具日期字样。"""
    return any(keyword in (text or "") for keyword in _PRINT_KEYWORDS)
