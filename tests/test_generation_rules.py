"""生成文档规则：模板列与保存文件名列都必须唯一命中，以及按钮文案。"""

from __future__ import annotations

import pytest

from fx.domain.generation_rules import (
    BUILTIN_OUTPUT_FILENAME_HEADER_PATTERN,
    BUILTIN_TEMPLATE_RULE_ID,
    DocumentGenerationRule,
    default_generation_rules,
    diagnose_generation_rules,
    generation_button_label,
    match_generation_rules,
    rule_from_dict,
    rule_to_dict,
)


def test_default_rule_matches_only_the_historical_template_column() -> None:
    rules = default_generation_rules()
    matched = match_generation_rules([" 模板文件 ", "备注", "模版文件备选", "保存文件名"], rules)

    assert len(matched) == 1
    assert matched[0].column == " 模板文件 "
    assert matched[0].rule.id == BUILTIN_TEMPLATE_RULE_ID


def test_blank_filename_pattern_falls_back_to_builtin_headers() -> None:
    """老配置没写保存列正则时，仍认历史表头「保存文件名 / 输出文件名」。"""
    rules = default_generation_rules()
    for header in ("保存文件名", "输出文件名"):
        matched = match_generation_rules(["模板文件", header], rules)
        assert len(matched) == 1
        assert matched[0].filename_column == header


def test_custom_filename_pattern_picks_the_configured_column() -> None:
    """保存列改成业务列名后，不再要求表里必须有「保存文件名」。"""
    rule = DocumentGenerationRule(
        id="r1",
        label="落线",
        header_pattern=r"^落线模板$",
        filename_header_pattern=r"^落线保存名$",
    )
    matched = match_generation_rules(["落线模板", "落线保存名", "备注"], [rule])

    assert len(matched) == 1
    assert matched[0].column == "落线模板"
    assert matched[0].filename_column == "落线保存名"


def test_missing_filename_column_hides_the_rule() -> None:
    """模板列能命中、保存列命中不上时，该规则不产出生成入口。"""
    rule = DocumentGenerationRule(
        id="r1",
        label="落线",
        header_pattern=r"^落线模板$",
        filename_header_pattern=r"^落线保存名$",
    )
    assert match_generation_rules(["落线模板", "保存文件名"], [rule]) == []


def test_rule_with_zero_or_many_hits_is_skipped() -> None:
    rule = DocumentGenerationRule(id="wide", label="宽", header_pattern="模板")
    none = match_generation_rules(["姓名", "数量", "保存文件名"], [rule])
    many = match_generation_rules(["封网模板", "落线模板", "保存文件名"], [rule])

    assert none == []
    assert many == []


def test_earlier_rule_keeps_a_column_later_rules_also_match() -> None:
    first = DocumentGenerationRule(id="a", label="甲", header_pattern=r"^模板文件$")
    second = DocumentGenerationRule(id="b", label="乙", header_pattern="模板")
    matched = match_generation_rules(["模板文件", "保存文件名"], [first, second])

    assert [item.rule.id for item in matched] == ["a"]


def test_blank_label_uses_the_sheet_name() -> None:
    assert generation_button_label("", "落线后", "Word") == "生成落线后Word文档"
    assert generation_button_label("封网", "落线后", "Excel") == "生成封网Excel文档"


def test_diagnose_reports_which_side_failed() -> None:
    """诊断结果要能说清是模板列还是保存列没命中，供状态栏提示。"""
    rule = DocumentGenerationRule(
        id="r1",
        label="落线",
        header_pattern=r"^落线模板$",
        filename_header_pattern=r"^落线保存名$",
    )

    template_miss = diagnose_generation_rules(["模板文件", "落线保存名"], [rule])[0]
    assert template_miss.template_column is None
    assert template_miss.filename_column == "落线保存名"
    assert template_miss.is_usable is False
    assert "模板列" in (template_miss.unusable_reason() or "")

    filename_miss = diagnose_generation_rules(["落线模板", "保存文件名"], [rule])[0]
    assert filename_miss.template_column == "落线模板"
    assert filename_miss.filename_column is None
    assert "保存文件名列" in (filename_miss.unusable_reason() or "")

    ok = diagnose_generation_rules(["落线模板", "落线保存名"], [rule])[0]
    assert ok.is_usable is True
    assert ok.unusable_reason() is None


def test_diagnose_reports_ambiguous_hits() -> None:
    rule = DocumentGenerationRule(
        id="r1",
        label="落线",
        header_pattern="模板",
        filename_header_pattern="保存名",
    )
    outcome = diagnose_generation_rules(
        ["封网模板", "落线模板", "甲保存名", "乙保存名"],
        [rule],
    )[0]

    assert outcome.template_hits == ("封网模板", "落线模板")
    assert outcome.filename_hits == ("甲保存名", "乙保存名")
    assert outcome.is_usable is False


def test_invalid_filename_pattern_is_treated_as_no_hit() -> None:
    rule = DocumentGenerationRule(
        id="r1",
        label="落线",
        header_pattern=r"^落线模板$",
        filename_header_pattern="[unclosed",
    )
    matched = match_generation_rules(["落线模板", "保存文件名"], [rule])
    assert matched == []


def test_rule_dict_roundtrip_keeps_filename_pattern() -> None:
    rule = DocumentGenerationRule(
        id="r1",
        label="落线",
        header_pattern=r"^落线模板$",
        filename_header_pattern=r"^落线保存名$",
    )
    assert rule_from_dict(rule_to_dict(rule)) == rule


def test_rule_from_legacy_dict_without_filename_pattern_still_works() -> None:
    """老版本存下的规则没有保存列字段，读回时应回退到默认正则。"""
    legacy = {"id": "old", "label": "旧", "header_pattern": r"^模板文件$"}
    rule = rule_from_dict(legacy)

    assert rule is not None
    assert rule.filename_header_pattern == ""
    assert rule.effective_filename_pattern == BUILTIN_OUTPUT_FILENAME_HEADER_PATTERN


@pytest.mark.parametrize("bad", [{"id": "", "header_pattern": "x"}, {"id": "a", "header_pattern": ""}])
def test_rule_from_dict_rejects_incomplete_rows(bad: dict[str, str]) -> None:
    assert rule_from_dict(bad) is None


def test_invalid_filename_pattern_in_stored_dict_is_dropped() -> None:
    raw = {
        "id": "r1",
        "label": "坏",
        "header_pattern": r"^模板文件$",
        "filename_header_pattern": "[unclosed",
    }
    assert rule_from_dict(raw) is None
