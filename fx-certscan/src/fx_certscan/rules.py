"""可配置的有效期规则：匹配条件 + 失效日策略 + 求值。

规则模型刻意做成「数据驱动」而非代码分支，用户可以自由增删改，
不必改代码即可适配新证件类型。求值顺序严格遵循业务语义：

1. 按 ``priority`` 降序匹配，先命中先得；
2. ``PERMANENT`` 命中即短路 —— 该证件不看纸面日期（场景②「工程师」）；
3. ``OFFSET_FROM_TODAY`` 覆盖纸面日期（场景④「基本养老保险」要求近三个月）；
4. ``OFFSET_FROM_ISSUE`` 以签发日为基准加偏移（场景③「质量检查员」5 年）；
5. 默认 ``EXTRACT_DATE`` 走日期抽取，多候选取**最近失效日**（场景⑤双重有效期）。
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
    has_long_term_marker,
    normalize_text,
    pick_expiry_candidate,
)
from fx_certscan.types import CertStatus, OcrLine, Verdict

__all__ = [
    "DEFAULT_WARN_DAYS",
    "MatchMode",
    "RuleSet",
    "Strategy",
    "ValidityRule",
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
    warn_days: int | None = None
    """该规则下「即将过期」的提前天数；``None`` 表示用全局默认。"""

    priority: int = 0
    enabled: bool = True
    note: str = ""
    """给用户看的说明，例如「仅用于长期有效证件」。"""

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
        return {
            "name": self.name,
            "match_substring": self.match_substring,
            "match_mode": self.match_mode.value,
            "strategy": self.strategy.value,
            "offset_years": self.offset_years,
            "offset_days": self.offset_days,
            "warn_days": self.warn_days,
            "priority": self.priority,
            "enabled": self.enabled,
            "note": self.note,
        }

    @classmethod
    def from_dict(cls, raw: dict[str, Any]) -> ValidityRule:
        """从字典构造；无法识别的枚举值退回默认，避免一条坏规则拖垮整套配置。"""
        return cls(
            name=str(raw.get("name", "")).strip() or "未命名规则",
            match_substring=str(raw.get("match_substring", "")),
            match_mode=_coerce_enum(MatchMode, raw.get("match_mode"), MatchMode.CONTAINS),
            strategy=_coerce_enum(Strategy, raw.get("strategy"), Strategy.EXTRACT_DATE),
            offset_years=int(raw.get("offset_years", 0) or 0),
            offset_days=int(raw.get("offset_days", 0) or 0),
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
                name="基本养老保险（近 3 个月）",
                match_substring="基本养老保险",
                strategy=Strategy.OFFSET_FROM_TODAY,
                offset_days=90,
                warn_days=15,
                priority=95,
                note="示例：忽略纸面有效期，要求为近 3 个月内开具。",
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
) -> Verdict:
    """
    对一张图片的 OCR 结果求值。

    Args:
        lines: OCR 行（含坐标）。
        rule_set: 规则集合。
        today: 用于计算的「今天」，默认取系统日期；测试可注入。
        extra_text: 额外参与匹配的文本（如文件名），可为空。

    Returns:
        包含状态、到期日、剩余天数与判定依据的 :class:`Verdict`。
    """
    reference = today or date.today()
    flat = "".join(line.text for line in lines)
    match_text = normalize_text(flat + "\n" + extra_text)

    if not match_text.strip():
        return Verdict(
            status=CertStatus.UNRECOGNIZED,
            reason="OCR 未识别到任何文本，图片可能模糊或不是文字图片。",
        )

    rule = rule_set.first_match(match_text)
    hits, has_long_term = extract_date_hits(lines, flat_text=flat)

    if rule is not None:
        verdict = _apply_rule(rule, hits, has_long_term, reference)
        if verdict is not None:
            return verdict

    return _evaluate_by_dates(hits, has_long_term, reference, rule_set)


def _apply_rule(
    rule: ValidityRule,
    hits: Sequence[DateHit],
    has_long_term: bool,
    today: date,
) -> Verdict | None:
    """按规则策略计算结论；无法得出时返回 ``None`` 交给默认流程。"""
    if rule.strategy is Strategy.PERMANENT:
        return Verdict(
            status=CertStatus.PERMANENT,
            reason=f"命中规则「{rule.name}」：该证件长期有效，不参与过期判断。",
            rule_name=rule.name,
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
