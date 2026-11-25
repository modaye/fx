"""规则引擎测试：覆盖需求文档中的 6 类证件场景。"""

from __future__ import annotations

from datetime import date

import pytest

from fx_certscan.payments import PaymentBase, PaymentWindow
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
    assert verdict.configured_period == "长期"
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
    assert verdict.configured_period == "5年"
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


def test_configured_period_uses_rule_offset_not_printed_text() -> None:
    """信息表的「有效期限」跟规则配置走：3 年 10 天，而不是证面上的 5 年。"""
    custom = rule_set_of(
        ValidityRule(
            name="质检三年",
            match_substring="质量检查员",
            strategy=Strategy.OFFSET_FROM_ISSUE,
            offset_years=3,
            offset_days=10,
        )
    )
    verdict = evaluate(
        lines("质量检查员证书", "发证日期：2024年01月01日", "有效期限 5年"),
        custom,
        today=TODAY,
    )

    assert verdict.configured_period == "3年10天"
    assert verdict.expires_on == date(2027, 1, 11)


def test_configured_period_survives_missing_issue_date() -> None:
    """没有发证日时到期日走兜底，配置的年限仍然要带出来。"""
    custom = rule_set_of(
        ValidityRule(
            name="质检三年",
            match_substring="质量检查员",
            strategy=Strategy.OFFSET_FROM_ISSUE,
            offset_years=3,
        )
    )
    verdict = evaluate(lines("质量检查员证书", "没有日期"), custom, today=TODAY)

    assert verdict.configured_period == "3年"


# --------------------------------------------------------------------------- #
# 场景 ④：含「养老保险」→ 核对最近 3 个月是否有缴费记录
# --------------------------------------------------------------------------- #


def _payment_text(months: list[str], *, print_date: str = "2026年10月10日") -> list[OcrLine]:
    """构造一份参保证明的 OCR 结果：表头 + 缴费月份行 + 打印时间。"""
    body = ["四川省社会保险个人参保证明", "企业职工基本养老保险 参保缴费"]
    body.append("缴费月份 缴费基数 单位金额 个人金额")
    body += [f"{code} 22938 3670.08 1835.04" for code in months]
    if print_date:
        body.append(f"打印时间：{print_date}")
    return lines(*body)


def test_scenario_4_recent_payments_satisfied() -> None:
    """
    默认口径是「基准 = 扫描当天所在月，且不包含当月」。

    今天是 2026-11-07，窗口为 8/9/10 月；明细覆盖这三个月 → 有效，且不虚构到期日。
    证明上的打印时间不参与这个默认窗口。
    """
    verdict = evaluate(
        _payment_text(["202608", "202609", "202610"]),
        default_rules(),
        today=TODAY,
    )

    assert verdict.status is CertStatus.VALID
    assert verdict.expires_on is None
    assert "2026-08、2026-09、2026-10" in verdict.reason
    assert "不含当月" in verdict.reason
    assert verdict.months_source == "全文泛匹配"


def test_scenario_4_stated_expiry_overrides_payments() -> None:
    """纸面「本证明有效期」已过 → 已过期，不再用缴费月份把材料救回来。"""
    verdict = evaluate(
        _payment_text(["202608", "202609", "202610"])
        + lines("本证明有效期至2025年12月31日"),
        default_rules(),
        today=TODAY,
    )

    assert verdict.status is CertStatus.EXPIRED
    assert verdict.expires_on == date(2025, 12, 31)


def test_scenario_4_ignores_captcha_validity_date() -> None:
    """验证码上的「有效期至」不是证件有效期，月份覆盖时仍为有效。"""
    verdict = evaluate(
        _payment_text(["202608", "202609", "202610"])
        + lines("验证码的有效期至2020年01月10日"),
        default_rules(),
        today=TODAY,
    )

    assert verdict.status is CertStatus.VALID
    assert verdict.expires_on is None
    assert "缴费" in verdict.reason


def test_scenario_4_future_stated_expiry_stays_valid_when_months_cover() -> None:
    """纸面有效期还没到，且窗口内月份都有缴费 → 有效，并带上那个日期。"""
    verdict = evaluate(
        _payment_text(["202608", "202609", "202610"])
        + lines("本证明有效期至2027年06月30日"),
        default_rules(),
        today=TODAY,
    )

    assert verdict.status is CertStatus.VALID
    assert verdict.expires_on == date(2027, 6, 30)


def test_scenario_4_missing_month_is_not_qualified() -> None:
    """默认窗口是 8/9/10 月，只有 9 月 → 不合格，并点名缺失月份。"""
    verdict = evaluate(
        _payment_text(["202606", "202607", "202609"]),
        default_rules(),
        today=TODAY,
    )

    assert verdict.status is CertStatus.NOT_QUALIFIED
    assert "2026-08" in verdict.reason
    assert "2026-10" in verdict.reason
    assert "缺少" in verdict.reason


def test_scenario_4_without_payment_months_needs_review() -> None:
    """命中规则但没有缴费月份明细 → 待核对，不能凭猜测定性。"""
    verdict = evaluate(
        lines("基本养老保险参保缴费证明", "打印时间：2026年10月10日"),
        default_rules(),
        today=TODAY,
    )

    assert verdict.status is CertStatus.NEEDS_REVIEW
    assert "缴费月份" in verdict.reason


def test_print_month_excluding_current_is_available() -> None:
    """
    可选口径：基准取打印/开具月，且不含当月。

    打印月为 10 月、明细覆盖 7/8/9 月时，这个口径判有效。
    默认口径（今天 + 不含当月，窗口 8/9/10）会因为缺 8 月和 10 月而判不合格。
    """
    rule = ValidityRule(
        name="打印月之前",
        match_substring="养老保险",
        strategy=Strategy.RECENT_PAYMENTS,
        required_months=3,
        payment_base=PaymentBase.PRINT_MONTH,
        include_current_month=False,
    )
    verdict = evaluate(
        _payment_text(["202607", "202608", "202609"]),
        rule_set_of(rule),
        today=TODAY,
    )

    assert verdict.status is CertStatus.VALID
    assert "2026-07、2026-08、2026-09" in verdict.reason


def test_legacy_payment_window_still_works() -> None:
    """旧写法 ``payment_window=`` 仍可用，且两个轴按它还原。"""
    rule = ValidityRule(
        name="旧口径",
        match_substring="养老保险",
        strategy=Strategy.RECENT_PAYMENTS,
        payment_window=PaymentWindow.PRINT_EXCLUDING,
    )

    assert rule.payment_base is PaymentBase.PRINT_MONTH
    assert rule.include_current_month is False
    assert rule.effective_window is PaymentWindow.PRINT_EXCLUDING


def test_medical_insurance_keyword_uses_payment_rule() -> None:
    """只有「医疗保险」时也走缴费核对，不再掉进普通日期逻辑。"""
    verdict = evaluate(
        lines("医疗保险参保缴费证明", "202608", "202609", "202610"),
        default_rules(),
        today=TODAY,
    )

    assert verdict.status is CertStatus.VALID
    assert verdict.rule_name.startswith("参保证明")


def test_recent_payments_uses_today_even_without_print_date() -> None:
    """默认基准就是扫描当天，不依赖证明上有没有打印日期。"""
    verdict = evaluate(
        lines(
            "基本养老保险参保缴费证明",
            "缴费月份 缴费基数",
            "202608 22938",
            "202609 22938",
            "202610 22938",
        ),
        default_rules(),
        today=date(2026, 11, 5),
    )

    assert verdict.status is CertStatus.VALID
    assert "2026-08、2026-09、2026-10" in verdict.reason


def test_scenario_4_offset_from_today_still_available_for_other_rules() -> None:
    """「今天 + N 天」策略仍可用于没有缴费明细的材料。"""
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


def test_rule_json_writes_both_new_and_legacy_window() -> None:
    """导出的 JSON 同时带两个轴与旧口径，旧版本读回也不会改变判定。"""
    rule = ValidityRule(
        name="参保",
        match_substring="养老",
        strategy=Strategy.RECENT_PAYMENTS,
        payment_base=PaymentBase.PRINT_MONTH,
        include_current_month=True,
    )

    raw = rule.to_dict()

    assert raw["payment_base"] == "print_month"
    assert raw["include_current_month"] is True
    assert raw["payment_window"] == "print_including"


def test_legacy_rule_json_keeps_original_window() -> None:
    """
    只有旧 ``payment_window`` 的配置按原值还原。

    历史配置里存的是「含当月」，升级后不能擅自改成新的默认「不含当月」。
    """
    rule = ValidityRule.from_dict(
        {
            "name": "旧规则",
            "match_substring": "养老",
            "strategy": "recent_payments",
            "payment_window": "today_including",
        }
    )

    assert rule.payment_base is PaymentBase.TODAY
    assert rule.include_current_month is True


def test_new_fields_win_over_legacy_window() -> None:
    """同时存在新旧字段时以新字段为准，避免旧字段把用户的修改盖回去。"""
    rule = ValidityRule.from_dict(
        {
            "name": "混合",
            "match_substring": "养老",
            "strategy": "recent_payments",
            "payment_window": "today_including",
            "payment_base": "today",
            "include_current_month": False,
        }
    )

    assert rule.include_current_month is False


def test_default_rules_exclude_current_month() -> None:
    """内置默认规则按「不包含本月」，与界面默认一致。"""
    payment_rule = next(
        r for r in default_rules().rules if r.strategy is Strategy.RECENT_PAYMENTS
    )

    assert payment_rule.payment_base is PaymentBase.TODAY
    assert payment_rule.include_current_month is False


def test_rule_from_bad_dict_falls_back_to_defaults() -> None:
    """单条坏规则不应导致整套配置加载失败。"""
    rule = ValidityRule.from_dict(
        {"name": "坏规则", "match_mode": "不存在的模式", "strategy": "不存在的策略"}
    )

    assert rule.match_mode is MatchMode.CONTAINS
    assert rule.strategy is Strategy.EXTRACT_DATE
