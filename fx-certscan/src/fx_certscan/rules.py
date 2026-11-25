"""可配置的有效期规则：匹配条件 + 失效日策略 + 求值。

规则模型刻意做成「数据驱动」而非代码分支，用户可以自由增删改，
不必改代码即可适配新证件类型。求值顺序严格遵循业务语义：

1. 按 ``priority`` 降序匹配，先命中先得；
2. ``PERMANENT`` 命中即短路 —— 该证件不看纸面日期（场景②「工程师」）；
3. ``RECENT_PAYMENTS`` 先看纸面有效期（验证码日期除外），再按规则上的
   「缴费窗口」核对最近 N 个月（场景④「参保证明」）；
4. ``OFFSET_FROM_TODAY`` 覆盖纸面日期（今天 + N 天，无缴费明细的材料适用）；
5. ``OFFSET_FROM_ISSUE`` 以签发日为基准加偏移（场景③「质量检查员」5 年）；
6. 默认 ``EXTRACT_DATE`` 走日期抽取，多候选取**最近失效日**（场景⑤双重有效期）。
"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass, field, replace
from datetime import date, timedelta
from enum import Enum
from pathlib import Path
from typing import Any, Iterable, Sequence

from loguru import logger

from fx_certscan.dates import (
    DateHit,
    extract_date_hits,
    find_stated_expiry,
    has_long_term_marker,
    normalize_text,
    pick_expiry_candidate,
)
from fx_certscan.payments import (
    DEFAULT_INCLUDE_CURRENT_MONTH,
    DEFAULT_PAYMENT_BASE,
    DEFAULT_REQUIRED_MONTHS,
    PaymentBase,
    PaymentWindow,
    YearMonth,
    check_recent_payments,
    mentions_payment_section,
)
from fx_certscan.types import CertStatus, OcrLine, Verdict

__all__ = [
    "DEFAULT_WARN_DAYS",
    "MatchMode",
    "PaymentBase",
    "PaymentWindow",
    "RuleSet",
    "Strategy",
    "ValidityRule",
    "configured_period_text",
    "default_rules",
    "evaluate",
    "load_rules",
    "save_rules",
]


DEFAULT_WARN_DAYS = 30
"""未单独指定时，「即将过期」的默认提前天数。"""


class MatchMode(str, Enum):
    """文本匹配方式。"""

    CONTAINS = "contains"
    """包含子串（默认，最直观）。"""

    REGEX = "regex"
    """正则匹配（高级用法）。"""

    ALL_OF = "all_of"
    """``match_substring`` 按 ``|`` 分隔，全部命中才算。"""

    ANY_OF = "any_of"
    """``match_substring`` 按 ``|`` 分隔，任一命中即可。"""


class Strategy(str, Enum):
    """失效日的计算策略。"""

    EXTRACT_DATE = "extract_date"
    """从证件文本中抽取日期（默认）。"""

    PERMANENT = "permanent"
    """永久有效，不参与过期判断。"""

    OFFSET_FROM_ISSUE = "offset_from_issue"
    """签发日 + 偏移（年/天）。"""

    RECENT_PAYMENTS = "recent_payments"
    """核对缴费月份是否覆盖最近 N 个月（社保参保证明类材料）。"""

    OFFSET_FROM_TODAY = "offset_from_today"
    """今天 + 偏移（天），忽略证件上的日期。"""


@dataclass(frozen=True)
class ValidityRule:
    """一条有效期规则。"""

    name: str
    match_substring: str = ""
    match_mode: MatchMode = MatchMode.CONTAINS
    strategy: Strategy = Strategy.EXTRACT_DATE
    offset_years: int = 0
    offset_days: int = 0
    required_months: int = DEFAULT_REQUIRED_MONTHS
    """``RECENT_PAYMENTS`` 策略要求覆盖的月数（默认 3 个月）。"""

    payment_base: PaymentBase = DEFAULT_PAYMENT_BASE
    """``RECENT_PAYMENTS`` 的基准月：扫描当天，或证明上的打印/开具月。"""

    include_current_month: bool = DEFAULT_INCLUDE_CURRENT_MONTH
    """
    是否把基准月当月算进「近 N 个月」窗口，默认**不包含**。

    当月社保通常尚未入账，把当月算进去会把正常证明误判成缺缴。
    """

    payment_window: PaymentWindow | None = None
    """
    兼容旧的「四选一」写法（旧规则文件与旧调用方）。

    给出时覆盖 :attr:`payment_base` 与 :attr:`include_current_month`；
    新代码请直接用那两个字段表达，两个轴各自可读、可测。
    """

    warn_days: int | None = None
    """该规则下「即将过期」的提前天数；``None`` 表示用全局默认。"""

    priority: int = 0
    enabled: bool = True
    note: str = ""
    """给用户看的说明，例如「仅用于长期有效证件」。"""

    def __post_init__(self) -> None:
        # 旧口径优先：旧配置文件与旧调用方只认识 payment_window。
        window = self.payment_window
        if window is not None:
            base, include_current = window.to_parts()
            object.__setattr__(self, "payment_base", base)
            object.__setattr__(self, "include_current_month", include_current)

    @property
    def effective_window(self) -> PaymentWindow:
        """由两个轴还原出的旧口径，便于写回兼容字段与旧版读取。"""
        return PaymentWindow.from_parts(self.payment_base, self.include_current_month)

    def matches(self, text: str) -> bool:
        """该规则的文本条件是否命中 ``text``（应为已归一化文本）。"""
        if not self.enabled:
            return False
        needle = self.match_substring.strip()
        if not needle:
            # 无匹配条件 = 命中一切，用于兜底规则
            return True
        if self.match_mode is MatchMode.REGEX:
            try:
                return re.search(needle, text) is not None
            except re.error:
                logger.warning("规则「{}」正则无效，已跳过: {}", self.name, needle)
                return False
        if self.match_mode in (MatchMode.ALL_OF, MatchMode.ANY_OF):
            parts = [p.strip() for p in needle.split("|") if p.strip()]
            if not parts:
                return False
            if self.match_mode is MatchMode.ALL_OF:
                return all(p in text for p in parts)
            return any(p in text for p in parts)
        return needle in text

    def to_dict(self) -> dict[str, Any]:
        """
        序列化为 JSON 友好的字典。

        同时写「两个轴」的新字段与旧的 ``payment_window``：新版本读新字段，
        旧版本仍能按原口径还原，不会因为升级配置而改变判定。
        """
        return {
            "name": self.name,
            "match_substring": self.match_substring,
            "match_mode": self.match_mode.value,
            "strategy": self.strategy.value,
            "offset_years": self.offset_years,
            "offset_days": self.offset_days,
            "required_months": self.required_months,
            "payment_base": self.payment_base.value,
            "include_current_month": self.include_current_month,
            "payment_window": self.effective_window.value,
            "warn_days": self.warn_days,
            "priority": self.priority,
            "enabled": self.enabled,
            "note": self.note,
        }

    @classmethod
    def from_dict(cls, raw: dict[str, Any]) -> ValidityRule:
        """
        从字典构造；无法识别的枚举值退回默认，避免一条坏规则拖垮整套配置。

        读取顺序：新字段 ``payment_base`` / ``include_current_month`` 优先；
        只有旧配置才回落 ``payment_window``，且**按旧值原样还原**，
        不擅自把用户原先的「含当月」改成默认的「不含当月」。
        """
        window = _optional_enum(PaymentWindow, raw.get("payment_window"))
        has_new_fields = "payment_base" in raw or "include_current_month" in raw
        if window is not None and not has_new_fields:
            base, include_current = window.to_parts()
        else:
            base = _coerce_enum(
                PaymentBase, raw.get("payment_base"), DEFAULT_PAYMENT_BASE
            )
            include_current = _coerce_bool(
                raw.get("include_current_month"), DEFAULT_INCLUDE_CURRENT_MONTH
            )
        return cls(
            name=str(raw.get("name", "")).strip() or "未命名规则",
            match_substring=str(raw.get("match_substring", "")),
            match_mode=_coerce_enum(MatchMode, raw.get("match_mode"), MatchMode.CONTAINS),
            strategy=_coerce_enum(Strategy, raw.get("strategy"), Strategy.EXTRACT_DATE),
            offset_years=int(raw.get("offset_years", 0) or 0),
            offset_days=int(raw.get("offset_days", 0) or 0),
            required_months=int(
                raw.get("required_months", DEFAULT_REQUIRED_MONTHS)
                or DEFAULT_REQUIRED_MONTHS
            ),
            payment_base=base,
            include_current_month=include_current,
            warn_days=_optional_int(raw.get("warn_days")),
            priority=int(raw.get("priority", 0) or 0),
            enabled=bool(raw.get("enabled", True)),
            note=str(raw.get("note", "")),
        )


def _coerce_enum(enum_cls: type[Enum], value: Any, default: Any) -> Any:
    try:
        return enum_cls(str(value))
    except (ValueError, TypeError):
        return default


def _optional_enum(enum_cls: type[Enum], value: Any) -> Any | None:
    """把配置值转成枚举；缺失或非法时返回 ``None``（交给调用方决定默认）。"""
    if value is None or value == "":
        return None
    try:
        return enum_cls(str(value))
    except (ValueError, TypeError):
        return None


def _coerce_bool(value: Any, default: bool) -> bool:
    """配置里的布尔：兼容 JSON 布尔与旧配置可能出现的字符串。"""
    if value is None or value == "":
        return default
    if isinstance(value, bool):
        return value
    text = str(value).strip().lower()
    if text in ("1", "true", "yes", "on", "是", "包含"):
        return True
    if text in ("0", "false", "no", "off", "否", "不包含"):
        return False
    return default



def _optional_int(value: Any) -> int | None:
    if value is None or value == "":
        return None
    try:
        return int(value)
    except (TypeError, ValueError):
        return None


def _add_years(base: date, years: int) -> date:
    """加年；2 月 29 日落到非闰年时取 2 月 28 日。"""
    try:
        return base.replace(year=base.year + years)
    except ValueError:
        return base.replace(year=base.year + years, day=28)


@dataclass
class RuleSet:
    """一组规则 + 全局参数。"""

    rules: list[ValidityRule] = field(default_factory=list)
    default_warn_days: int = DEFAULT_WARN_DAYS

    def sorted_rules(self) -> list[ValidityRule]:
        """按优先级降序；同优先级保持用户配置顺序（稳定排序）。"""
        return sorted(
            (r for r in self.rules if r.enabled),
            key=lambda r: -r.priority,
        )

    def first_match(self, text: str) -> ValidityRule | None:
        normalized = normalize_text(text)
        for rule in self.sorted_rules():
            if rule.matches(normalized):
                return rule
        return None

    def to_json(self) -> str:
        return json.dumps(
            {
                "version": 1,
                "default_warn_days": self.default_warn_days,
                "rules": [r.to_dict() for r in self.rules],
            },
            ensure_ascii=False,
            indent=2,
        )

    @classmethod
    def from_json(cls, text: str) -> RuleSet:
        raw = json.loads(text)
        rules = [ValidityRule.from_dict(item) for item in raw.get("rules", [])]
        return cls(
            rules=rules,
            default_warn_days=int(raw.get("default_warn_days", DEFAULT_WARN_DAYS)),
        )


def load_rules(path: Path) -> RuleSet:
    """从 JSON 文件读取规则；文件缺失或损坏时退回内置默认。"""
    if not path.is_file():
        return default_rules()
    try:
        return RuleSet.from_json(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        logger.warning("读取有效期规则失败，使用默认规则: {} ({})", path, exc)
        return default_rules()


def save_rules(path: Path, rule_set: RuleSet) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(rule_set.to_json() + "\n", encoding="utf-8")


def default_rules() -> RuleSet:
    """
    内置默认规则，对应需求文档中的典型场景。

    这些规则覆盖「无有效期字样但需按业务口径判定」的证件；有明确
    「有效期至」的证件不配置规则也能正确处理（走 ``EXTRACT_DATE``）。
    """
    return RuleSet(
        default_warn_days=DEFAULT_WARN_DAYS,
        rules=[
            ValidityRule(
                name="工程师（长期有效）",
                match_substring="工程师",
                strategy=Strategy.PERMANENT,
                priority=100,
                note="示例：出现「工程师」字样即视为永久有效。",
            ),
            ValidityRule(
                name="质量检查员（发证日 + 5 年）",
                match_substring="质量检查员",
                strategy=Strategy.OFFSET_FROM_ISSUE,
                offset_years=5,
                priority=90,
                note="示例：无有效期字样，按发证日期推算 5 年。",
            ),
            ValidityRule(
                name="参保证明（近 3 个月缴费）",
                match_substring=(
                    "参保证明|社会保险|参保缴费|养老保险|医疗保险|缴费记录|参保记录"
                ),
                match_mode=MatchMode.ANY_OF,
                strategy=Strategy.RECENT_PAYMENTS,
                required_months=3,
                payment_base=PaymentBase.TODAY,
                include_current_month=False,
                warn_days=15,
                priority=110,
                note=(
                    "默认以扫描当天所在月为基准、不包含当月，核对近 3 个月缴费。"
                    "纸面「本证明有效期」已过则直接判过期；验证码上的日期不算。"
                    "确实需要覆盖到本月时，把「包含本月」勾上。"
                ),
            ),
        ],
    )


# --------------------------------------------------------------------------- #
# 求值
# --------------------------------------------------------------------------- #


def evaluate(
    lines: Sequence[OcrLine],
    rule_set: RuleSet,
    *,
    today: date | None = None,
    extra_text: str = "",
    structured_months: Sequence[YearMonth] | None = None,
    image_texts: Sequence[str] | None = None,
) -> Verdict:
    """
    对一份材料的识别结果求值。材料可以是一张图片，也可以是合并后的 Word。

    Args:
        lines: OCR 行或正文行（含坐标；纯文本行坐标可为 0）。
        rule_set: 规则集合。
        today: 用于计算的「今天」，默认取系统日期；测试可注入。
        extra_text: 额外参与匹配的文本（如文件名），可为空。
        structured_months: Word 表格「缴费月份」列中已经抽好的月份。
        image_texts: 图片 OCR 原文。与全文分开传入，缴费月份才能标出来源。

    Returns:
        包含状态、到期日、剩余天数与判定依据的 :class:`Verdict`。
    """
    reference = today or date.today()
    flat = "".join(line.text for line in lines)
    # 匹配用「换行分隔」的文本：OCR 行拼接若不留分隔，跨行数字会粘连
    # （如金额 1835.04 与月份 202609 拼成 1835.04202609），导致月份/日期漏读。
    match_text = normalize_text("\n".join(line.text for line in lines) + "\n" + extra_text)

    if not match_text.strip():
        return Verdict(
            status=CertStatus.UNRECOGNIZED,
            reason="OCR 未识别到任何文本，图片可能模糊或不是文字图片。",
        )

    rule = rule_set.first_match(match_text)
    hits, has_long_term = extract_date_hits(lines, flat_text=flat)

    if rule is not None:
        verdict = _apply_rule(
            rule,
            hits,
            has_long_term,
            reference,
            match_text,
            structured_months=structured_months,
            image_texts=image_texts,
        )
        if verdict is None:
            # 例如「发证日 + N 年」但证面上没有发证日：状态仍按日期兜底，
            # 「有效期限」列仍要写出规则里配置的年限。
            verdict = _evaluate_by_dates(hits, has_long_term, reference, rule_set)
        return _attach_configured_period(verdict, rule)

    return _evaluate_by_dates(hits, has_long_term, reference, rule_set)


def configured_period_text(rule: ValidityRule) -> str:
    """
    规则要求写进信息表「有效期限」列的文字。

    只覆盖「发证日偏移」和「永久有效」：这两类的期限来自配置，
    而不是证面上印的「5 年」或一段日期。其余策略返回空串，列里保留抽取原文。
    """
    if rule.strategy is Strategy.PERMANENT:
        return "长期"
    if rule.strategy is not Strategy.OFFSET_FROM_ISSUE:
        return ""
    parts: list[str] = []
    if rule.offset_years:
        parts.append(f"{rule.offset_years}年")
    if rule.offset_days:
        parts.append(f"{rule.offset_days}天")
    return "".join(parts)


def _attach_configured_period(verdict: Verdict, rule: ValidityRule) -> Verdict:
    """把配置中的期限文字挂到结论上；规则不规定期限时原样返回。"""
    period = configured_period_text(rule)
    if not period:
        return verdict
    return replace(verdict, configured_period=period)


def _apply_rule(
    rule: ValidityRule,
    hits: Sequence[DateHit],
    has_long_term: bool,
    today: date,
    match_text: str = "",
    *,
    structured_months: Sequence[YearMonth] | None = None,
    image_texts: Sequence[str] | None = None,
) -> Verdict | None:
    """按规则策略计算结论；无法得出时返回 ``None`` 交给默认流程。"""
    if rule.strategy is Strategy.PERMANENT:
        return Verdict(
            status=CertStatus.PERMANENT,
            reason=f"命中规则「{rule.name}」：该证件长期有效，不参与过期判断。",
            rule_name=rule.name,
        )

    if rule.strategy is Strategy.RECENT_PAYMENTS:
        return _evaluate_recent_payments(
            rule,
            match_text,
            today,
            structured_months=structured_months,
            image_texts=image_texts,
        )

    if rule.strategy is Strategy.OFFSET_FROM_TODAY:
        expires = today + timedelta(days=rule.offset_days)
        days_left = rule.offset_days
        status = _classify(days_left, rule.warn_days)
        return Verdict(
            status=status,
            expires_on=expires,
            days_left=days_left,
            reason=(
                f"命中规则「{rule.name}」：要求为最近 {rule.offset_days} 天内出具，"
                f"按今天推算到期日 {expires.isoformat()}。"
            ),
            rule_name=rule.name,
        )

    if rule.strategy is Strategy.OFFSET_FROM_ISSUE:
        issue = _pick_issue_date(hits)
        if issue is None:
            return None
        expires = _add_years(issue, rule.offset_years) if rule.offset_years else issue
        if rule.offset_days:
            expires = expires + timedelta(days=rule.offset_days)
        days_left = (expires - today).days
        status = _classify(days_left, rule.warn_days)
        return Verdict(
            status=status,
            expires_on=expires,
            days_left=days_left,
            reason=(
                f"命中规则「{rule.name}」：以发证日 {issue.isoformat()} 为基准，"
                f"推算有效期至 {expires.isoformat()}。"
            ),
            rule_name=rule.name,
            source_text=issue.isoformat(),
        )

    # EXTRACT_DATE：交给通用的日期流程，但记住规则名
    return None


def _format_months(months: Sequence[YearMonth]) -> str:
    """``2026-09、2026-10``。空序列记为「无」，方便直接写进报告。"""
    return "、".join(str(month) for month in months) if months else "无"


def _evaluate_recent_payments(
    rule: ValidityRule,
    match_text: str,
    today: date,
    *,
    structured_months: Sequence[YearMonth] | None = None,
    image_texts: Sequence[str] | None = None,
) -> Verdict:
    """
    核对参保证明：纸面有效期优先，其次按规则上的缴费窗口核对月份。

    判定顺序：
    - 纸面「本证明有效期 / 有效期至」早于今天 → ``EXPIRED``。验证码日期不算；
    - 窗口内缺任何一个月 → ``NOT_QUALIFIED``；
    - 完全读不出缴费月份 → ``NEEDS_REVIEW``，不能把识别失败写成缺缴；
    - 有效期未过（或没有纸面有效期）且月份覆盖 → ``VALID``。

    窗口由 :attr:`ValidityRule.payment_base`（今天 / 打印月）与
    :attr:`ValidityRule.include_current_month`（是否含当月）两个轴决定。
    没有纸面有效期时不虚构到期日。
    """
    stated = find_stated_expiry(match_text)
    if stated is not None and stated < today:
        days_left = (stated - today).days
        return Verdict(
            status=CertStatus.EXPIRED,
            expires_on=stated,
            days_left=days_left,
            reason=(
                f"命中规则「{rule.name}」：纸面有效期已过（{stated.isoformat()}）。"
            ),
            rule_name=rule.name,
            source_text=stated.isoformat(),
        )

    coverage = check_recent_payments(
        match_text,
        today=today,
        required_months=rule.required_months,
        base=rule.payment_base,
        include_current=rule.include_current_month,
        structured_months=structured_months,
        image_texts=image_texts,
    )
    stated_note = f"纸面有效期至 {stated.isoformat()}。" if stated is not None else ""
    expires_on = stated
    days_left = (stated - today).days if stated is not None else None

    if coverage is None:
        hint = "未在文本中找到缴费月份（如 202609 形式）。"
        if mentions_payment_section(match_text):
            hint = "识别到「缴费月份」表头，但未能读出具体月份，请人工核对。"
        return Verdict(
            status=CertStatus.NEEDS_REVIEW,
            expires_on=expires_on,
            days_left=days_left,
            reason=f"命中规则「{rule.name}」：{stated_note}{hint}",
            rule_name=rule.name,
            covered_months="无",
            months_source="未识别",
        )

    if coverage.satisfied:
        return Verdict(
            status=CertStatus.VALID,
            expires_on=expires_on,
            days_left=days_left,
            reason=f"命中规则「{rule.name}」：{stated_note}{coverage.describe()}",
            rule_name=rule.name,
            source_text="、".join(month.code for month in coverage.required),
            covered_months=_format_months(coverage.found),
            missing_months="无",
            months_source=coverage.source,
        )

    return Verdict(
        status=CertStatus.NOT_QUALIFIED,
        expires_on=expires_on,
        days_left=days_left,
        reason=f"命中规则「{rule.name}」：{stated_note}{coverage.describe()}",
        rule_name=rule.name,
        source_text="、".join(month.code for month in coverage.missing),
        covered_months=_format_months(coverage.found),
        missing_months=_format_months(coverage.missing),
        months_source=coverage.source,
    )


def _pick_issue_date(hits: Sequence[DateHit]) -> date | None:
    """取「起始/签发」类日期：负分候选里最早的那个，否则取最小日期。"""
    negative = [h for h in hits if h.score < 0]
    if negative:
        return min(negative, key=lambda h: h.value).value
    if hits:
        return min(hits, key=lambda h: h.value).value
    return None


def _evaluate_by_dates(
    hits: Sequence[DateHit],
    has_long_term: bool,
    today: date,
    rule_set: RuleSet,
) -> Verdict:
    """默认流程：从抽取到的日期判定有效期。"""
    if has_long_term and not any(h.strong_expiry for h in hits):
        # 「至长期」「长期有效」这类写法：日期多半是成立日/起始日，不能当到期日。
        # 只有在存在明确的到期日标记时才继续按日期判定。
        return Verdict(
            status=CertStatus.PERMANENT,
            reason="文中出现「长期/永久」字样，视为长期有效。",
        )

    if not hits:
        return Verdict(
            status=CertStatus.UNRECOGNIZED,
            reason="未在证件文本中找到可用日期，请检查图片清晰度或补充规则。",
        )

    candidate = pick_expiry_candidate(hits)
    assert candidate is not None  # hits 非空时必然有值
    days_left = (candidate.value - today).days
    status = _classify(days_left, None, rule_set.default_warn_days)
    reason_parts = [f"到期日 {candidate.value.isoformat()}"]
    if candidate.reason:
        reason_parts.append(candidate.reason)
    if len(hits) > 1:
        reason_parts.append(f"共识别 {len(hits)} 个日期，取最接近到期的那个")
    return Verdict(
        status=status,
        expires_on=candidate.value,
        days_left=days_left,
        reason="；".join(reason_parts) + "。",
        source_text=candidate.raw,
    )


def _classify(
    days_left: int,
    rule_warn_days: int | None,
    default_warn_days: int = DEFAULT_WARN_DAYS,
) -> CertStatus:
    """把剩余天数映射为状态。负数即过期，``0`` 表示今天到期（仍算即将过期）。"""
    if days_left < 0:
        return CertStatus.EXPIRED
    warn = rule_warn_days if rule_warn_days is not None else default_warn_days
    if days_left <= max(0, warn):
        return CertStatus.URGENT
    return CertStatus.VALID
