"""规则引擎测试：覆盖需求文档中的 6 类证件场景。"""

from __future__ import annotations

from datetime import date

import pytest

from fx_certscan.rules import (
    MatchMode,
    RuleSet,
    Strategy,
    ValidityRule,
    evaluate,
    default_rules,
)
from fx_certscan.types import CertStatus, OcrLine, Rect

TODAY = date(2026, 11, 7)


def line(text: str, top: float = 0.0) -> OcrLine:
    return OcrLine(text=text, score=0.95, rect=Rect(0.0, top, 400.0, top + 30.0))


def lines(*texts: str) -> list[OcrLine]:
    """按行构建 OCR 结果（每行间隔 40px，模拟真实版面）。"""
    return [line(text, top=index * 40.0) for index, text in enumerate(texts)]


def rule_set_of(*rules: ValidityRule, warn_days: int = 30) -> RuleSet:
    return RuleSet(rules=list(rules), default_warn_days=warn_days)


# --------------------------------------------------------------------------- #
# 场景 ①：证件上有明显「有效期」字样 → 直接判断
# --------------------------------------------------------------------------- #


def test_scenario_1_explicit_expiry_valid() -> None:
    """有「有效期至」且未到期 → 有效，并给出到期日。"""
    verdict = evaluate(
        lines("某某资格证书", "发证日期：2020年05月01日", "有效期至：2028年12月31日"),
        RuleSet(),
        today=TODAY,
    )

    assert verdict.status is CertStatus.VALID
    assert verdict.expires_on == date(2028, 12, 31)
    assert verdict.days_left is not None and verdict.days_left > 0


def test_scenario_1_explicit_expiry_expired() -> None:
    """有「有效期至」但已过期 → 已过期。"""
    verdict = evaluate(
        lines("某某资格证书", "有效期至：2025年12月31日"),
        RuleSet(),
        today=TODAY,
    )

    assert verdict.status is CertStatus.EXPIRED
    assert verdict.expires_on == date(2025, 12, 31)
    assert verdict.days_left is not None and verdict.days_left < 0


def test_scenario_1_expiring_soon() -> None:
    """剩余天数在提醒阈值内 → 即将过期。"""
    verdict = evaluate(
        lines("有效期至：2026年12月01日"),
        RuleSet(default_warn_days=30),
        today=TODAY,
    )

    assert verdict.status is CertStatus.URGENT
    assert verdict.days_left == 24


# --------------------------------------------------------------------------- #
# 场景 ②：无「有效期」字样，但包含「工程师」→ 永久有效
# --------------------------------------------------------------------------- #


def test_scenario_2_permanent_by_rule() -> None:
    """含「工程师」时按规则判为永久有效，且忽略纸面日期。"""
    verdict = evaluate(
        lines("注册工程师证书", "授予日期：2018年03月15日"),
        default_rules(),
        today=TODAY,
    )

    assert verdict.status is CertStatus.PERMANENT
    assert "工程师" in verdict.rule_name
    # 永久有效不给出到期日，避免误导
    assert verdict.expires_on is None


def test_scenario_2_permanent_wins_over_expiry_text() -> None:
    """即使证件上印着已过期的日期，永久规则也应短路，不再判过期。"""
    verdict = evaluate(
        lines("高级工程师证", "有效期至：2020年01月01日"),
        default_rules(),
        today=TODAY,
    )

    assert verdict.status is CertStatus.PERMANENT


def test_long_term_text_without_rule_is_permanent() -> None:
    """没有配置规则、但文中写「长期有效」时也判永久有效。"""
    verdict = evaluate(
        lines("营业执照", "营业期限：长期有效"),
        RuleSet(),
        today=TODAY,
    )

    assert verdict.status is CertStatus.PERMANENT


def test_long_term_wins_over_issue_date() -> None:
    """
    「营业期限：2015-08-20 至长期」：成立日期不能当作到期日。

    这类写法里唯一的日期是起始日，若按日期判定会误判为已过期。
    """
    verdict = evaluate(
        lines(
            "营业执照",
            "成立日期：2015年08月20日",
            "营业期限：2015年08月20日至长期",
        ),
        RuleSet(),
        today=TODAY,
    )

    assert verdict.status is CertStatus.PERMANENT
    assert verdict.expires_on is None


def test_explicit_expiry_still_wins_over_permanent_text() -> None:
    """同时出现「长期」与明确「有效期至」时，以明确的到期日为准。"""
    verdict = evaluate(
        lines("某某证书", "有效期至：2025年12月31日", "备注：长期提供技术支持"),
        RuleSet(),
        today=TODAY,
    )

    assert verdict.status is CertStatus.EXPIRED
    assert verdict.expires_on == date(2025, 12, 31)


# --------------------------------------------------------------------------- #
# 场景 ③：含「质量检查员」→ 发证日 + 5 年
# --------------------------------------------------------------------------- #


def test_scenario_3_offset_from_issue_expired() -> None:
    """发证日 2020-05-01 + 5 年 = 2025-05-01，早于今天 → 已过期。"""
    verdict = evaluate(
        lines("质量检查员证书", "发证日期：2020年05月01日"),
        default_rules(),
        today=TODAY,
    )

    assert verdict.status is CertStatus.EXPIRED
    assert verdict.expires_on == date(2025, 5, 1)
    assert "质量检查员" in verdict.rule_name


def test_scenario_3_offset_from_issue_valid() -> None:
    """发证日 2023-06-01 + 5 年 = 2028-06-01 → 有效。"""
    verdict = evaluate(
        lines("质量检查员证书", "发证日期：2023年06月01日"),
        default_rules(),
        today=TODAY,
    )

    assert verdict.status is CertStatus.VALID
    assert verdict.expires_on == date(2028, 6, 1)


def test_offset_years_handles_leap_day() -> None:
    """2 月 29 日 + 年 应落到 2 月 28 日，不能抛异常。"""
    custom = rule_set_of(
        ValidityRule(
            name="闰日测试",
            match_substring="闰日",
            strategy=Strategy.OFFSET_FROM_ISSUE,
            offset_years=1,
        )
    )
    verdict = evaluate(
        [line("闰日证书 发证日期：2024年02月29日")],
        custom,
        today=TODAY,
    )

    assert verdict.expires_on == date(2025, 2, 28)


# --------------------------------------------------------------------------- #
# 场景 ④：含「基本养老保险」→ 今天 + 90 天，忽略纸面日期
# --------------------------------------------------------------------------- #


def test_scenario_4_offset_from_today_overrides_printed_date() -> None:
    """纸面上写着很久以后才到期，但按业务口径应是「今天 + 90 天」。"""
    verdict = evaluate(
        lines(
            "基本养老保险参保缴费证明",
            "开具日期：2026年01月01日",
            "有效期至：2028年12月31日",
        ),
        default_rules(),
        today=TODAY,
    )

    assert verdict.status is CertStatus.VALID
    assert verdict.expires_on == date(2026, 11, 7) + __import__("datetime").timedelta(days=90)
    # 明确说明是规则覆盖，而不是采用纸面日期
    assert "最近 90 天" in verdict.reason


def test_scenario_4_can_be_expired_by_rule_warn_days() -> None:
    """规则自定义 warn_days 时，用规则的天数判断「即将过期」。"""
    rule = ValidityRule(
        name="近 15 天证明",
        match_substring="近15天证明",
        strategy=Strategy.OFFSET_FROM_TODAY,
        offset_days=10,
        warn_days=10,
    )
    verdict = evaluate(lines("近15天证明文件"), rule_set_of(rule), today=TODAY)

    assert verdict.status is CertStatus.URGENT


# --------------------------------------------------------------------------- #
# 场景 ⑤：双重有效期 —— 取最近失效的那个
# --------------------------------------------------------------------------- #


def test_scenario_5_dual_validity_picks_earliest_expiry() -> None:
    """
    总有效期到 2030 年，但「定期登记」到 2026 年 12 月 —— 应取更近的。

    这里用一条规则显式表达：命中「定期登记」时以发证日 + 1 年为准，
    从而得到比总有效期更早的失效日。
    """
    rule = ValidityRule(
        name="定期登记（1 年）",
        match_substring="定期登记",
        strategy=Strategy.OFFSET_FROM_ISSUE,
        offset_years=1,
        priority=50,
    )
    verdict = evaluate(
        lines(
            "资质证书",
            "发证日期：2025年12月31日",
            "总有效期至：2030年12月31日",
            "定期登记有效期至：2026年12月31日",
        ),
        rule_set_of(rule),
        today=TODAY,
    )

    # 规则命中后以发证日 + 1 年为准（2026-12-31），早于总有效期 2030
    assert verdict.expires_on == date(2026, 12, 31)
    assert verdict.expires_on < date(2030, 12, 31)
    # 距今天 54 天，超过默认 30 天提醒阈值 → 有效（但比总有效期紧迫得多）
    assert verdict.days_left == 54
    assert verdict.status is CertStatus.VALID


# --------------------------------------------------------------------------- #
# 其他边界
# --------------------------------------------------------------------------- #


def test_no_date_and_no_long_term_is_unrecognized() -> None:
    """没有任何日期也没有长期字样 → 未识别。"""
    verdict = evaluate(lines("某某行业协会"), RuleSet(), today=TODAY)

    assert verdict.status is CertStatus.UNRECOGNIZED
    assert verdict.expires_on is None


def test_empty_ocr_is_unrecognized() -> None:
    """OCR 无文本时给出明确说明。"""
    verdict = evaluate([], RuleSet(), today=TODAY)

    assert verdict.status is CertStatus.UNRECOGNIZED
    assert "未识别" in verdict.reason or "模糊" in verdict.reason


@pytest.mark.parametrize(
    ("mode", "substring", "text", "expected"),
    [
        (MatchMode.CONTAINS, "工程师", "注册工程师证书", True),
        (MatchMode.CONTAINS, "工程师", "质量检查员", False),
        (MatchMode.ANY_OF, "工程师|技师", "高级技师", True),
        (MatchMode.ALL_OF, "工程师|注册", "注册工程师", True),
        (MatchMode.ALL_OF, "工程师|注册", "工程师", False),
        (MatchMode.REGEX, r"质量.*员", "质量检查员", True),
        (MatchMode.REGEX, r"[", "任意文本", False),
    ],
)
def test_match_modes(mode: MatchMode, substring: str, text: str, expected: bool) -> None:
    """四种匹配方式都要按预期工作（正则非法时安全返回 False）。"""
    rule = ValidityRule(name="t", match_substring=substring, match_mode=mode)

    assert rule.matches(text) is expected


def test_disabled_rule_is_ignored() -> None:
    """禁用的规则不参与匹配。"""
    rule = ValidityRule(
        name="已停用",
        match_substring="工程师",
        strategy=Strategy.PERMANENT,
        enabled=False,
    )
    verdict = evaluate(lines("工程师证书", "有效期至：2028年01月01日"), rule_set_of(rule), today=TODAY)

    assert verdict.status is CertStatus.VALID


def test_priority_decides_winner() -> None:
    """多条规则同时命中时，优先级高的生效。"""
    rules = rule_set_of(
        ValidityRule(
            name="低优先级",
            match_substring="证书",
            strategy=Strategy.OFFSET_FROM_TODAY,
            offset_days=10,
            priority=1,
        ),
        ValidityRule(
            name="高优先级",
            match_substring="证书",
            strategy=Strategy.PERMANENT,
            priority=99,
        ),
    )
    verdict = evaluate(lines("某某证书"), rules, today=TODAY)

    assert verdict.status is CertStatus.PERMANENT
    assert verdict.rule_name == "高优先级"


def test_rule_set_json_roundtrip() -> None:
    """规则集合可序列化并原样读回。"""
    original = default_rules()
    restored = RuleSet.from_json(original.to_json())

    assert restored.default_warn_days == original.default_warn_days
    assert len(restored.rules) == len(original.rules)
    assert [r.name for r in restored.rules] == [r.name for r in original.rules]
    assert restored.rules[1].strategy is Strategy.OFFSET_FROM_ISSUE
    assert restored.rules[1].offset_years == 5


def test_rule_from_bad_dict_falls_back_to_defaults() -> None:
    """单条坏规则不应导致整套配置加载失败。"""
    rule = ValidityRule.from_dict(
        {"name": "坏规则", "match_mode": "不存在的模式", "strategy": "不存在的策略"}
    )

    assert rule.match_mode is MatchMode.CONTAINS
    assert rule.strategy is Strategy.EXTRACT_DATE
