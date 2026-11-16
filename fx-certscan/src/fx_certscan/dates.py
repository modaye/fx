"""从 OCR 文本中抽取日期候选，并为每个候选打「到期可信度」分。

设计来自实测经验：证件排版五花八门，只靠一个正则取第一个日期会大量误判。
这里的做法是**找出所有日期再打分**：

- 命中「有效期至 / 截止日期」等强势关键词 → 高分；
- 紧邻「至 / 到」→ 高分（常见于「自 A 至 B」）；
- 邻近「发证日期 / 出生日期」等起始词 → 负分；
- 「日期A 至 日期B」成对出现时，B 视为到期日、A 降为起始日。

与纯文本方案相比，这里额外利用 OCR 的**坐标**：当关键词与日期在同一行或
垂直方向上紧邻时，比固定字符窗口更可靠（证件排版常有多列）。
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from datetime import date
from typing import Iterable, Sequence

from fx_certscan.types import OcrLine, Rect

__all__ = [
    "DateHit",
    "LONG_TERM_KEYWORDS",
    "extract_date_hits",
    "find_stated_expiry",
    "has_long_term_marker",
    "normalize_text",
    "pick_expiry_candidate",
]


# 明确指向「到期」的措辞。顺序重要：越具体的越靠前，命中即停止叠加。
EXPIRY_KEYWORDS: tuple[str, ...] = (
    "有效期至",
    "有效期到",
    "有效期限至",
    "有效期限到",
    "有效截止",
    "截止日期",
    "失效日期",
    "到期日期",
    "到期日",
    "终止日期",
    "资格有效期",
    "证书有效期",
    "本证书有效期",
    "有效日期",
    "有效至",
    "有效到",
    "到期",
    "有效期",
)

# 末字属于这些的措辞，几乎可以确定后面跟的是「到期日」而非起始日。
_STRONG_TAIL = ("至", "到", "截止", "失效", "终止")

# 指向「起始 / 签发」的措辞，会显著降低该日期作为到期日的可信度。
ISSUE_KEYWORDS: tuple[str, ...] = (
    "发证日期",
    "签发日期",
    "颁发日期",
    "批准日期",
    "注册日期",
    "生产日期",
    "出厂日期",
    "出生日期",
    "出生年月",
    "生效日期",
    "起始日期",
    "发证时间",
    "签发时间",
    "领证日期",
    "初领日期",
    "办证日期",
    "授予日期",
)

LONG_TERM_KEYWORDS: tuple[str, ...] = (
    "长期有效",
    "永久有效",
    "无固定期限",
    "长期",
    "永久",
)

_FULLWIDTH = {0x3000: " "}
_FULLWIDTH.update({c: chr(c - 0xFEE0) for c in range(0xFF01, 0xFF5F)})

_CN_DIGITS = {
    "〇": 0,
    "○": 0,
    "零": 0,
    "O": 0,
    "o": 0,
    "一": 1,
    "二": 2,
    "两": 2,
    "三": 3,
    "四": 4,
    "五": 5,
    "六": 6,
    "七": 7,
    "八": 8,
    "九": 9,
}

_CN_DATE_RE = re.compile(
    r"([〇○零Oo0一二三四五六七八九两]{4,6})\s*年\s*([一二三四五六七八九十]{1,3})\s*月"
    r"(?:\s*([一二三四五六七八九十]{1,3})\s*日?)?"
)

_NUM_DATE_RES: tuple[re.Pattern[str], ...] = (
    # 2025年12月31日 / 2025-12-31 / 2025.12.31 / 2025/12/31
    re.compile(
        r"(?<!\d)((?:19|20)\d{2})\s*[年\-./．]\s*(\d{1,2})\s*[月\-./．]\s*(\d{1,2})\s*日?"
    ),
    # 2025年12月（缺日：取当月最后一天，保守不提前放过）
    re.compile(r"(?<!\d)((?:19|20)\d{2})\s*[年\-./．]\s*(\d{1,2})\s*月?(?!\s*\d)"),
    # 20251231
    re.compile(r"(?<!\d)((?:19|20)\d{2})(\d{2})(\d{2})(?!\d)"),
)

# 紧邻这些字符的「纯数字日期」多半是编号的一部分（如 PX20240110、AQ2024099887）
_CODE_PREFIX_RE = re.compile(r"[A-Za-z]{1,8}\s*$")

_RANGE_SEPARATOR_RE = re.compile(r"[至到\-—–－~～]+")

# 参保证明上要当真的「本证明有效期」。长的写法放前面，避免被短的截断。
_STATED_EXPIRY_RE = re.compile(r"有效期至|有效期限|本证明有效期|截止日期|有效至|有效期")

# 验证码、查询码上的「有效期」不是证件本身的有效期。
_CAPTCHA_CONTEXT_RE = re.compile(r"验证码|查询码|校验码|二维码")


@dataclass
class DateHit:
    """一个日期候选及其可信度。"""

    value: date
    raw: str
    score: float = 0.0
    reason: str = ""
    strong_expiry: bool = False
    """是否被明确标记为「到期日」（强势关键词或区间终点）。"""

    @property
    def has_positive_score(self) -> bool:
        return self.score > 0


def normalize_text(text: str) -> str:
    """全角转半角，并修正 OCR 在数字串中常见的 O/0、l/1 混淆。"""
    out = "".join(_FULLWIDTH.get(ord(ch), ch) for ch in text)
    # 数字串内部：两侧都是数字时替换（最可靠）
    out = re.sub(r"(?<=[0-9])[OoD](?=[0-9])", "0", out)
    out = re.sub(r"(?<=[0-9])[lI|](?=[0-9])", "1", out)
    # 数字串末尾：OCR 常把年份最后一位识别成 l/I（如「202l」）
    out = re.sub(r"(?<=[0-9]{3})[lI](?![0-9A-Za-z])", "1", out)
    return out


def _cn_year_to_int(raw: str) -> int | None:
    digits = [str(_CN_DIGITS[ch]) for ch in raw if ch in _CN_DIGITS]
    if len(digits) < 4:
        return None
    if len(digits) > 4:
        # OCR 可能把「〇」重复识别，去掉相邻重复后再取前四位
        dedup = [c for i, c in enumerate(digits) if i == 0 or c != digits[i - 1]]
        digits = dedup if len(dedup) >= 4 else digits
    return int("".join(digits[:4]))


def _cn_to_int(raw: str) -> int | None:
    raw = raw.strip()
    if not raw:
        return None
    if "十" in raw:
        left, _, right = raw.partition("十")
        hi = _CN_DIGITS.get(left[-1]) if left else 1
        lo = _CN_DIGITS.get(right[0]) if right else 0
        if hi is None or lo is None:
            return None
        return hi * 10 + lo
    if all(ch in _CN_DIGITS for ch in raw):
        return int("".join(str(_CN_DIGITS[ch]) for ch in raw))
    return None


def _safe_date(year: int, month: int, day: int) -> date | None:
    if not (1900 <= year <= 2100 and 1 <= month <= 12 and 1 <= day <= 31):
        return None
    try:
        return date(year, month, day)
    except ValueError:
        return None


def _month_end(year: int, month: int) -> date | None:
    for day in range(31, 0, -1):
        d = _safe_date(year, month, day)
        if d is not None:
            return d
    return None


def _looks_like_code(text: str, start: int) -> bool:
    """
    判断 ``text[start]`` 处开始的纯数字是否更像编号而不是日期。

    证件的证书编号常见形如 ``PX20240110``、``AQ2024099887``：年份紧随字母前缀，
    若当成日期会产生「无日期证件被判过期」这类严重误判。
    """
    return _CODE_PREFIX_RE.search(text[max(0, start - 10) : start]) is not None


def _iter_date_hits(flat_text: str) -> tuple[list[DateHit], list[tuple[int, int]]]:
    """找出文本中所有日期，返回命中列表与已占用区间。"""
    hits: list[DateHit] = []
    taken: list[tuple[int, int]] = []

    def overlaps(start: int, end: int) -> bool:
        return any(not (end <= s or start >= e) for s, e in taken)

    for index, pattern in enumerate(_NUM_DATE_RES):
        for match in pattern.finditer(flat_text):
            if overlaps(match.start(), match.end()):
                continue
            if index == 2 and _looks_like_code(flat_text, match.start()):
                # 连续数字紧跟字母前缀时几乎都是编号，不是日期
                continue
            if index == 1:
                value = _month_end(int(match.group(1)), int(match.group(2)))
            else:
                value = _safe_date(
                    int(match.group(1)), int(match.group(2)), int(match.group(3))
                )
            if value is None:
                continue
            hits.append(DateHit(value=value, raw=match.group(0)))
            taken.append((match.start(), match.end()))

    for match in _CN_DATE_RE.finditer(flat_text):
        if overlaps(match.start(), match.end()):
            continue
        year = _cn_year_to_int(match.group(1))
        month = _cn_to_int(match.group(2))
        if year is None or month is None:
            continue
        day = _cn_to_int(match.group(3)) if match.group(3) else None
        value = (
            _month_end(year, month) if day is None else _safe_date(year, month, day)
        )
        if value is None:
            continue
        hits.append(DateHit(value=value, raw=match.group(0)))
        taken.append((match.start(), match.end()))

    return hits, taken


def _score_by_text(flat_text: str, hits: list[DateHit], spans: list[tuple[int, int]]) -> None:
    """按日期在文本中的位置前后打分（不使用坐标时的兜底方案）。"""
    for hit, (start, end) in zip(hits, spans, strict=True):
        window = flat_text[max(0, start - 16) : min(len(flat_text), end + 16)]
        before = flat_text[max(0, start - 16) : start]
        score = 0.0
        reasons: list[str] = []

        for keyword in EXPIRY_KEYWORDS:
            if keyword in window:
                score += 60
                reasons.append(f"命中「{keyword}」")
                if keyword.endswith(_STRONG_TAIL):
                    hit.strong_expiry = True
                break

        if re.search(r"[至到]\s*$", before[-3:]):
            score += 40
            reasons.append("紧邻「至/到」")
            hit.strong_expiry = True

        for keyword in ISSUE_KEYWORDS:
            if keyword in before:
                score -= 70
                reasons.append(f"邻近「{keyword}」")
                break

        hit.score += score
        if reasons:
            hit.reason = "、".join(reasons)


def _pair_ranges(flat_text: str, hits: list[DateHit], spans: list[tuple[int, int]]) -> None:
    """处理「日期A 至 日期B」：B 是到期日，A 降为起始日。"""
    for i, (left_hit, (_ls, left_end)) in enumerate(zip(hits, spans, strict=True)):
        for j, (right_hit, (right_start, _re)) in enumerate(zip(hits, spans, strict=True)):
            if i == j or right_start < left_end:
                continue
            gap = flat_text[left_end:right_start]
            if not (0 <= len(gap) <= 6):
                continue
            if _RANGE_SEPARATOR_RE.fullmatch(gap) is None:
                continue
            if not right_hit.strong_expiry:
                right_hit.score += 90
                right_hit.strong_expiry = True
                suffix = "前接「至」（区间终点）"
                right_hit.reason = (
                    f"{right_hit.reason}、{suffix}" if right_hit.reason else suffix
                )
            left_hit.score -= 60
            left_hit.strong_expiry = False
            left_hit.reason = (
                f"{left_hit.reason}、区间起点" if left_hit.reason else "区间起点"
            )


def _line_score(line: OcrLine, nearby: Sequence[OcrLine]) -> tuple[float, bool, str]:
    """
    依据坐标给某一行的日期打分。

    同一行内的关键词权重最高；上下相邻行（垂直间距小于行高 1.5 倍）次之。
    返回 ``(分数, 是否为强势到期日, 依据)``。
    """
    own = line.text
    score = 0.0
    reasons: list[str] = []
    strong = False

    for keyword in EXPIRY_KEYWORDS:
        if keyword in own:
            score += 70
            reasons.append(f"同行「{keyword}」")
            if keyword.endswith(_STRONG_TAIL):
                strong = True
            break
    else:
        for other in nearby:
            if any(keyword in other.text for keyword in EXPIRY_KEYWORDS):
                score += 45
                reasons.append("相邻行「有效期」")
                break

    for keyword in ISSUE_KEYWORDS:
        if keyword in own:
            score -= 70
            reasons.append(f"同行「{keyword}」")
            break
        if any(keyword in other.text for other in nearby):
            score -= 45
            reasons.append("相邻行「签发/发证日期」")
            break

    return score, strong, "、".join(reasons)


def extract_date_hits(
    lines: Iterable[OcrLine],
    *,
    flat_text: str | None = None,
) -> tuple[list[DateHit], bool]:
    """
    从 OCR 行中抽取日期候选并打分。

    Args:
        lines: OCR 结果行（含坐标）。
        flat_text: 可选的已拼接文本；默认由各行拼接。

    Returns:
        ``(日期候选列表, 是否出现「长期/永久」字样)``
    """
    line_list = list(lines)
    if flat_text is None:
        flat_text = "".join(line.text for line in line_list)
    normalized_flat = normalize_text(flat_text)

    hits, spans = _iter_date_hits(normalized_flat)
    has_long_term = any(kw in normalized_flat for kw in LONG_TERM_KEYWORDS)
    if not hits:
        return [], has_long_term

    # 文本级打分（覆盖字符窗口内的关键词）
    _score_by_text(normalized_flat, hits, spans)
    # 区间配对（「自 A 至 B」）
    _pair_ranges(normalized_flat, hits, spans)

    # 坐标级补充打分：把命中日期映射回所在行，按版面邻居加权
    _apply_coordinate_scores(hits, line_list)

    return hits, has_long_term


def _apply_coordinate_scores(hits: list[DateHit], lines: Sequence[OcrLine]) -> None:
    """用 OCR 坐标增强打分：同一行/相邻行的关键词才算数。"""
    for hit in hits:
        matched_line = _line_containing(hit.raw, lines)
        if matched_line is None:
            continue
        neighbors = _vertical_neighbors(matched_line, lines)
        delta, strong, reason = _line_score(matched_line, neighbors)
        if delta == 0 and not reason:
            continue
        hit.score += delta
        if strong:
            hit.strong_expiry = True
        if reason:
            hit.reason = f"{hit.reason}、{reason}" if hit.reason else reason


def _line_containing(raw: str, lines: Sequence[OcrLine]) -> OcrLine | None:
    """找出包含该日期原文的行（归一化后比较）。"""
    target = normalize_text(raw).replace(" ", "")
    for line in lines:
        if target and target in normalize_text(line.text).replace(" ", ""):
            return line
    return None


def _vertical_neighbors(line: OcrLine, lines: Sequence[OcrLine]) -> list[OcrLine]:
    """同一行或垂直方向紧邻的行（阈值取行高的 1.5 倍）。"""
    threshold = max(line.rect.height, 1.0) * 1.5
    out: list[OcrLine] = []
    for other in lines:
        if other is line:
            continue
        if other.rect.vertical_gap_to(line.rect) <= threshold:
            out.append(other)
    return out


def has_long_term_marker(lines: Sequence[OcrLine], *, flat_text: str | None = None) -> bool:
    """文本中是否出现「长期 / 永久」字样。"""
    text = flat_text if flat_text is not None else "".join(line.text for line in lines)
    normalized = normalize_text(text)
    return any(kw in normalized for kw in LONG_TERM_KEYWORDS)


def find_stated_expiry(text: str) -> date | None:
    """
    在「有效期至 / 本证明有效期 / 截止日期」后 40 个字符内取日期。

    多处命中时取最晚的那个，与使用者脚本一致。关键词前面紧挨着
    「验证码 / 查询码 / 校验码 / 二维码」的命中被丢掉，避免把查询码的
    有效期当成证件有效期。

    Returns:
        纸面有效期；没有可用日期时返回 ``None``。
    """
    source = normalize_text(text or "")
    found: list[date] = []
    for match in _STATED_EXPIRY_RE.finditer(source):
        prefix = source[max(0, match.start() - 8) : match.start()]
        if _CAPTCHA_CONTEXT_RE.search(prefix):
            continue
        window = source[match.end() : match.end() + 40]
        hits, _spans = _iter_date_hits(window)
        if hits:
            found.append(hits[0].value)
    return max(found) if found else None


def pick_expiry_candidate(hits: Sequence[DateHit]) -> DateHit | None:
    """
    选出最可能代表「到期日」的候选。

    规则：
    1. 有明显正分的优先，其次按分数高、日期晚（到期日通常晚于签发日）；
    2. 全部没有正分时，退回「取最大日期」的经验做法；
    3. 没有任何候选时返回 ``None``。
    """
    if not hits:
        return None
    positive = [h for h in hits if h.has_positive_score]
    if positive:
        return max(positive, key=lambda h: (h.score, h.value))
    return max(hits, key=lambda h: h.value)
