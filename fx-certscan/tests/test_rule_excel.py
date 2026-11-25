"""规则 Excel 读写：往返一致、表头容错与坏值兜底。"""

from __future__ import annotations

import io

import pytest
from openpyxl import Workbook, load_workbook

from fx_certscan.payments import PaymentBase
from fx_certscan.rule_excel import (
    GLOBAL_SHEET_TITLE,
    RULE_HEADERS,
    RULE_SHEET_TITLE,
    RuleExcelError,
    read_rule_set,
    rule_set_from_bytes,
    rule_set_to_bytes,
)
from fx_certscan.rules import (
    DEFAULT_WARN_DAYS,
    MatchMode,
    RuleSet,
    Strategy,
    ValidityRule,
    default_rules,
)


def _rule(**kwargs) -> ValidityRule:  # noqa: ANN003
    base = {
        "name": "参保证明",
        "match_substring": "养老|医疗",
        "match_mode": MatchMode.ANY_OF,
        "strategy": Strategy.RECENT_PAYMENTS,
        "required_months": 3,
        "payment_base": PaymentBase.TODAY,
        "include_current_month": False,
        "warn_days": 15,
    }
    base.update(kwargs)
    return ValidityRule(**base)  # type: ignore[arg-type]


def _sheet_of(payload: bytes):
    return load_workbook(io.BytesIO(payload))


def test_export_has_both_sheets_and_headers() -> None:
    """导出含「规则」与「全局参数」两张表，表头与列定义一致。"""
    payload = rule_set_to_bytes(default_rules())

    workbook = _sheet_of(payload)
    assert workbook.sheetnames == [RULE_SHEET_TITLE, GLOBAL_SHEET_TITLE]
    sheet = workbook[RULE_SHEET_TITLE]
    headers = [cell.value for cell in sheet[1]]
    assert tuple(headers) == RULE_HEADERS
    assert sheet.freeze_panes == "A2"


def test_export_freezes_header_and_adds_filter() -> None:
    """冻结表头并给数据区加筛选，长表也好看好用。"""
    sheet = _sheet_of(rule_set_to_bytes(default_rules()))[RULE_SHEET_TITLE]

    assert sheet.freeze_panes == "A2"
    assert sheet.auto_filter.ref is not None


def test_roundtrip_preserves_every_field() -> None:
    """导出再导入，所有字段原样还原。"""
    original = RuleSet(
        rules=[
            _rule(),
            _rule(
                name="质检员",
                match_substring="质量检查员",
                match_mode=MatchMode.CONTAINS,
                strategy=Strategy.OFFSET_FROM_ISSUE,
                offset_years=5,
                warn_days=None,
            ),
            _rule(
                name="打印月口径",
                payment_base=PaymentBase.PRINT_MONTH,
                include_current_month=True,
                required_months=6,
            ),
        ]
    )

    restored = rule_set_from_bytes(rule_set_to_bytes(original)).rule_set

    assert [r.name for r in restored.rules] == [r.name for r in original.rules]
    first, second, third = restored.rules
    assert first.match_mode is MatchMode.ANY_OF
    assert first.strategy is Strategy.RECENT_PAYMENTS
    assert first.warn_days == 15
    assert second.offset_years == 5
    assert second.strategy is Strategy.OFFSET_FROM_ISSUE
    assert second.warn_days is None
    assert third.payment_base is PaymentBase.PRINT_MONTH
    assert third.include_current_month is True
    assert third.required_months == 6


def test_roundtrip_preserves_enabled_flag() -> None:
    """「启用」列写成 是/否，读回后仍是布尔。"""
    original = RuleSet(rules=[_rule(name="停用的", enabled=False)])

    restored = rule_set_from_bytes(rule_set_to_bytes(original)).rule_set

    assert restored.rules[0].enabled is False


def test_roundtrip_keeps_global_warn_days() -> None:
    """全局临期天数写在「全局参数」表，读回一致。"""
    original = RuleSet(rules=[_rule()], default_warn_days=45)

    restored = rule_set_from_bytes(rule_set_to_bytes(original)).rule_set

    assert restored.default_warn_days == 45


def test_row_order_decides_priority() -> None:
    """表格越靠上的规则优先级越高，与设置界面一致。"""
    original = RuleSet(
        rules=[_rule(name="第一"), _rule(name="第二"), _rule(name="第三")]
    )

    restored = rule_set_from_bytes(rule_set_to_bytes(original)).rule_set

    priorities = [rule.priority for rule in restored.rules]
    assert priorities[0] > priorities[1] > priorities[2]


def test_import_tolerates_reordered_and_extra_columns() -> None:
    """
    用户把列调序、并插入自己的备注列，仍能正确解析。

    这是选 Excel 而不是 JSON 的主要理由：手工维护时列顺序不该成为坑。
    """
    workbook = Workbook()
    sheet = workbook.active
    sheet.title = RULE_SHEET_TITLE
    sheet.append(["匹配字符", "规则名称", "我自己加的备注", "有效期策略", "启用"])
    sheet.append(["养老保险", "社保", "随手记", "近 N 个月有缴费记录（社保类）", "是"])
    buffer = io.BytesIO()
    workbook.save(buffer)

    result = rule_set_from_bytes(buffer.getvalue())

    assert len(result.rule_set.rules) == 1
    rule = result.rule_set.rules[0]
    assert rule.match_substring == "养老保险"
    assert rule.name == "社保"
    assert rule.strategy is Strategy.RECENT_PAYMENTS
    assert "我自己加的备注" in " ".join(result.issues)


def test_import_reports_missing_columns_and_keeps_defaults() -> None:
    """缺列不失败：缺失项按默认值，且问题清单告知用户。"""
    workbook = Workbook()
    sheet = workbook.active
    sheet.title = RULE_SHEET_TITLE
    sheet.append(["规则名称", "匹配字符", "有效期策略"])
    sheet.append(["只有三列", "测试", "永久有效（忽略纸面日期）"])
    buffer = io.BytesIO()
    workbook.save(buffer)

    result = rule_set_from_bytes(buffer.getvalue())

    rule = result.rule_set.rules[0]
    assert rule.strategy is Strategy.PERMANENT
    assert rule.payment_base is PaymentBase.TODAY
    assert rule.include_current_month is False
    assert any("未出现" in issue for issue in result.issues)


def test_import_accepts_raw_enum_values() -> None:
    """单元格写底层 value（脚本生成的表）也能认。"""
    workbook = Workbook()
    sheet = workbook.active
    sheet.title = RULE_SHEET_TITLE
    sheet.append(["规则名称", "匹配字符", "有效期策略", "基准月", "包含本月"])
    sheet.append(["脚本生成", "养老", "recent_payments", "print_month", "include"])
    buffer = io.BytesIO()
    workbook.save(buffer)

    rule = rule_set_from_bytes(buffer.getvalue()).rule_set.rules[0]

    assert rule.strategy is Strategy.RECENT_PAYMENTS
    assert rule.payment_base is PaymentBase.PRINT_MONTH
    assert rule.include_current_month is True


def test_import_accepts_yes_no_booleans() -> None:
    """「包含本月」写 是/否 也认，不强制中文标签。"""
    workbook = Workbook()
    sheet = workbook.active
    sheet.title = RULE_SHEET_TITLE
    sheet.append(["规则名称", "匹配字符", "包含本月"])
    sheet.append(["是口径", "养老", "否"])
    buffer = io.BytesIO()
    workbook.save(buffer)

    rule = rule_set_from_bytes(buffer.getvalue()).rule_set.rules[0]

    assert rule.include_current_month is False


def test_include_current_handles_substring_trap() -> None:
    """
    「包含本月」是「不包含本月」的子串，不能因此把「不包含」读成「包含」。

    这是本列最容易写错的地方，专门守住。
    """
    workbook = Workbook()
    sheet = workbook.active
    sheet.title = RULE_SHEET_TITLE
    sheet.append(["规则名称", "匹配字符", "包含本月"])
    sheet.append(["陷阱", "养老", "不包含本月"])
    buffer = io.BytesIO()
    workbook.save(buffer)

    rule = rule_set_from_bytes(buffer.getvalue()).rule_set.rules[0]

    assert rule.include_current_month is False


def test_import_skips_blank_rows() -> None:
    """中间的空行不会变成规则。"""
    workbook = Workbook()
    sheet = workbook.active
    sheet.title = RULE_SHEET_TITLE
    sheet.append(["规则名称", "匹配字符"])
    sheet.append(["一条", "甲"])
    sheet.append([])
    sheet.append(["二条", "乙"])
    buffer = io.BytesIO()
    workbook.save(buffer)

    rules = rule_set_from_bytes(buffer.getvalue()).rule_set.rules

    assert [rule.name for rule in rules] == ["一条", "二条"]


def test_import_names_unnamed_rows() -> None:
    """没写名称的行给一个带行号的默认名，便于用户回表里找。"""
    workbook = Workbook()
    sheet = workbook.active
    sheet.title = RULE_SHEET_TITLE
    sheet.append(["规则名称", "匹配字符"])
    sheet.append([None, "甲"])
    buffer = io.BytesIO()
    workbook.save(buffer)

    rule = rule_set_from_bytes(buffer.getvalue()).rule_set.rules[0]

    assert "第 2 行" in rule.name


def test_import_finds_header_after_title_rows() -> None:
    """用户在表头上方加了一行说明，仍能找到真正的表头。"""
    workbook = Workbook()
    sheet = workbook.active
    sheet.title = RULE_SHEET_TITLE
    sheet.append(["证件有效期规则导出"])
    sheet.append([])
    sheet.append(["规则名称", "匹配字符", "有效期策略"])
    sheet.append(["有标题", "甲", "永久有效（忽略纸面日期）"])
    buffer = io.BytesIO()
    workbook.save(buffer)

    result = rule_set_from_bytes(buffer.getvalue())

    assert result.rule_set.rules[0].name == "有标题"


def test_import_falls_back_to_first_sheet() -> None:
    """工作表被改名时退回第一张表，而不是直接失败。"""
    workbook = Workbook()
    sheet = workbook.active
    sheet.title = "我的规则"
    sheet.append(["规则名称", "匹配字符"])
    sheet.append(["改名了", "甲"])
    buffer = io.BytesIO()
    workbook.save(buffer)

    rules = rule_set_from_bytes(buffer.getvalue()).rule_set.rules

    assert rules[0].name == "改名了"


def test_import_without_header_raises() -> None:
    """完全没有表头时给出可操作的错误，而不是返回空规则集。"""
    workbook = Workbook()
    sheet = workbook.active
    sheet.append(["随便写点什么", "别的"])
    buffer = io.BytesIO()

    workbook.save(buffer)

    with pytest.raises(RuleExcelError) as excinfo:
        rule_set_from_bytes(buffer.getvalue())

    assert "表头" in str(excinfo.value)


def test_import_rejects_non_excel_payload() -> None:
    """不是工作簿的字节要抛明确异常，便于界面提示「文件格式不正确」。"""
    with pytest.raises(RuleExcelError):
        rule_set_from_bytes(b"not an xlsx at all")


def test_bad_warn_days_falls_back_with_issue() -> None:
    """全局临期天数写成文字时退回默认，并记一条问题。"""
    workbook = Workbook()
    sheet = workbook.active
    sheet.title = RULE_SHEET_TITLE
    sheet.append(["规则名称", "匹配字符"])
    sheet.append(["一条", "甲"])
    globals_sheet = workbook.create_sheet(GLOBAL_SHEET_TITLE)
    globals_sheet.append(["全局临期提醒天数", "很久"])
    buffer = io.BytesIO()
    workbook.save(buffer)

    result = rule_set_from_bytes(buffer.getvalue())

    assert result.rule_set.default_warn_days == DEFAULT_WARN_DAYS
    assert any("临期" in issue for issue in result.issues)


def test_default_warn_days_used_when_global_sheet_missing() -> None:
    """没有「全局参数」表时用默认天数，不报警。"""
    workbook = Workbook()
    sheet = workbook.active
    sheet.title = RULE_SHEET_TITLE
    sheet.append(["规则名称", "匹配字符"])
    sheet.append(["一条", "甲"])
    buffer = io.BytesIO()
    workbook.save(buffer)

    result = rule_set_from_bytes(buffer.getvalue())

    assert result.rule_set.default_warn_days == DEFAULT_WARN_DAYS


def test_required_months_is_clamped() -> None:
    """月数超范围时收敛到上限，避免误填导致永远不满足。"""
    workbook = Workbook()
    sheet = workbook.active
    sheet.title = RULE_SHEET_TITLE
    sheet.append(["规则名称", "匹配字符", "近几月"])
    sheet.append(["超额", "甲", 999])
    buffer = io.BytesIO()
    workbook.save(buffer)

    rule = rule_set_from_bytes(buffer.getvalue()).rule_set.rules[0]

    assert rule.required_months == 24


def test_write_and_read_from_disk(tmp_path) -> None:
    """落盘的 xlsx 能被同一个入口读回。"""
    path = tmp_path / "rules.xlsx"
    from fx_certscan.rule_excel import write_rule_set

    write_rule_set(RuleSet(rules=[_rule(name="落盘")]), path)
    result = read_rule_set(path)

    assert path.is_file()
    assert result.rule_set.rules[0].name == "落盘"


def test_read_missing_file_raises(tmp_path) -> None:
    """文件不存在时抛明确异常。"""
    with pytest.raises(RuleExcelError):
        read_rule_set(tmp_path / "nope.xlsx")
