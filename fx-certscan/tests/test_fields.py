"""字段抽取：标签变体、日期区间、身份证派生与陷阱。"""

from __future__ import annotations

import pytest

from fx_certscan.fields import (
    ExtractedFields,
    FIELD_REGISTRY,
    FieldKind,
    extract_fields,
    extract_validity_range,
    field_label,
    find_labeled_value,
    id_card_birth_date,
    id_card_gender,
    is_valid_id_card,
    split_date_range,
)
from fx_certscan.types import OcrLine, Rect


def lines(*texts: str) -> list[OcrLine]:
    """把若干行文本包成 OCR 行（坐标只为满足纵向相邻判定）。"""
    return [
        OcrLine(text=text, score=1.0, rect=Rect(0.0, index * 20.0, 400.0, index * 20.0 + 18.0))
        for index, text in enumerate(texts)
    ]


VALID_ID = "500101199207075335"
"""校验位正确、第 17 位为奇（男）的样例号。"""

FEMALE_ID = "500101199207075343"
"""校验位正确、第 17 位为偶（女）的样例号。"""


class TestIdCard:
    def test_accepts_valid_number(self) -> None:
        assert is_valid_id_card(VALID_ID) is True

    def test_rejects_bad_check_digit(self) -> None:
        assert is_valid_id_card(VALID_ID[:-1] + "9") is False

    def test_rejects_short_or_non_digit(self) -> None:
        assert is_valid_id_card("500101920707533") is False
        assert is_valid_id_card("50010119920707533X") is False
        assert is_valid_id_card("") is False

    def test_gender_from_sequence(self) -> None:
        assert id_card_gender(VALID_ID) == "男"
        assert id_card_gender(FEMALE_ID) == "女"

    def test_gender_empty_when_invalid(self) -> None:
        assert id_card_gender("123") == ""

    def test_birth_date_from_number(self) -> None:
        assert id_card_birth_date(VALID_ID).isoformat() == "1992-07-07"

    def test_birth_date_none_when_invalid(self) -> None:
        assert id_card_birth_date("not an id") is None


class TestSplitDateRange:
    def test_two_dates(self) -> None:
        assert split_date_range("2015.01.01-2035.01.01") == ("2015-01-01", "2035-01-01")

    def test_chinese_writing(self) -> None:
        assert split_date_range("2020年5月1日至2025年5月1日") == ("2020-05-01", "2025-05-01")

    def test_single_date_is_treated_as_expiry(self) -> None:
        assert split_date_range("2029年12月31日") == ("", "2029-12-31")

    def test_long_term_goes_to_expiry_side(self) -> None:
        assert split_date_range("长期") == ("", "长期")

    def test_empty(self) -> None:
        assert split_date_range("") == ("", "")


class TestLabelMatching:
    def test_finds_value_after_colon(self) -> None:
        found = find_labeled_value(lines("姓名：张三"), ("姓名", "持证人"))
        assert found is not None
        assert found[0] == "张三"

    def test_tolerates_space_inside_label(self) -> None:
        """OCR 常把「性 别」拆开写。"""
        found = find_labeled_value(lines("性 别 女"), ("性别",))
        assert found is not None
        assert found[0] == "女"

    def test_rejects_swallowed_longer_label(self) -> None:
        """「有效期至」里的「有效期」不能当成「有效期限」标签。"""
        assert find_labeled_value(lines("有效期至：2029年12月31日"), ("有效期",)) is None

    def test_rejects_inside_longer_label(self) -> None:
        """「身份证号」里的「证号」不能抽成证书编号。"""
        assert find_labeled_value(lines("身份证号：500101199207075335"), ("证号",)) is None

    def test_rejects_prefixed_label_by_default(self) -> None:
        """「使用有效期至」不能当成普通「有效期至」。"""
        assert find_labeled_value(lines("使用有效期至：2027年06月30日"), ("有效期至",)) is None

    def test_prefixed_label_allowed_when_asked(self) -> None:
        found = find_labeled_value(
            lines("使用有效期至：2027年06月30日"),
            ("使用有效期至",),
            reject_prefixes=False,
        )
        assert found is not None
        assert found[0] == "2027年06月30日"


class TestExtractFields:
    def test_builder_certificate(self) -> None:
        """建造师证：姓名、编号、单位、专业、有效期、使用有效期各归各位。"""
        result = extract_fields(
            lines(
                "一级建造师注册证书",
                "姓名：李四",
                f"身份证号：{VALID_ID}",
                "证书编号：渝150201900001",
                "聘用企业：某某建设有限公司",
                "注册专业：建筑工程",
                "有效期至：2029年12月31日",
                "使用有效期至：2027年06月30日",
            )
        )

        assert result.get("name") == "李四"
        assert result.get("cert_no") == "渝150201900001"
        assert result.get("employer") == "某某建设有限公司"
        assert result.get("major") == "建筑工程"
        assert result.get("valid_to") == "2029-12-31"
        assert result.get("use_valid_to") == "2027-06-30"

    def test_employer_not_overwritten_by_address(self) -> None:
        """「工作单位」与「住址」是两个字段，不能互相顶替。"""
        result = extract_fields(
            lines("工作单位：某某建筑公司", "住址：重庆市渝北区某路1号")
        )

        assert result.get("employer") == "某某建筑公司"
        assert result.get("address") == "重庆市渝北区某路1号"

    def test_id_card_tolerates_spaces(self) -> None:
        result = extract_fields(lines(f"公民身份号码 {VALID_ID}"))
        assert result.get("id_card") == VALID_ID

    def test_invalid_id_card_kept_without_derivation(self) -> None:
        """校验位不对仍保留卡面号码，但不用它推导性别和出生日期。"""
        result = extract_fields(lines("身份证号：500101199207075339"))
        assert result.get("id_card") == "500101199207075339"
        assert result.get("gender") == ""
        assert result.get("birth_date") == ""

    def test_gender_derived_from_id_card(self) -> None:
        result = extract_fields(lines(f"公民身份号码 {FEMALE_ID}"))
        assert result.get("gender") == "女"

    def test_explicit_gender_not_overwritten(self) -> None:
        """卡面写了性别时以卡面为准，不被身份证号推导覆盖。"""
        result = extract_fields(lines(f"性 别 男", f"公民身份号码 {FEMALE_ID}"))
        assert result.get("gender") == "男"

    def test_birth_date_derived_from_id_card(self) -> None:
        result = extract_fields(lines(f"公民身份号码 {VALID_ID}"))
        assert result.get("birth_date") == "1992-07-07"

    def test_title_line_is_ignored(self) -> None:
        """「职称证书」是标题，不是「职称 = 证书」。"""
        result = extract_fields(lines("职称证书", "职称名称：高级工程师"))
        assert result.get("title") == "高级工程师"

    def test_period_range_split_into_from_and_to(self) -> None:
        """身份证卡面只写一个区间，起止两列都要有值。"""
        result = extract_fields(lines("有效期限 2015.01.01-2035.01.01"))

        assert result.get("valid_from") == "2015-01-01"
        assert result.get("valid_to") == "2035-01-01"

    def test_long_term_period_kept_as_text(self) -> None:
        """「长期」不是日期，原样保留在终止位。"""
        result = extract_fields(lines("有效期限：长期"))
        assert result.get("valid_to") == "长期"

    def test_years_period_kept_as_text(self) -> None:
        result = extract_fields(lines("有效期限 5年"))
        assert result.get("valid_period") == "5年"

    def test_value_on_next_line(self) -> None:
        """标签与值分行是常见排版，要能取到下一行。"""
        result = extract_fields(lines("姓 名", "张三"))
        assert result.get("name") == "张三"

    def test_only_requested_keys(self) -> None:
        result = extract_fields(lines("姓名：张三", "住址：某路1号"), keys=["name"])
        assert result.values == {"name": "张三"}

    def test_unknown_key_ignored(self) -> None:
        result = extract_fields(lines("姓名：张三"), keys=["name", "不存在字段"])
        assert "不存在字段" not in result.values

    def test_no_labels_yields_empty(self) -> None:
        result = extract_fields(lines("这是一段与证件无关的文字"))
        assert result.has_any() is False

    def test_source_text_records_trigger_line(self) -> None:
        """保留命中行，便于人工核对抽得对不对。"""
        result = extract_fields(lines("姓名：张三"))
        assert "姓名" in result.source_text["name"]

    def test_filled_count(self) -> None:
        result = extract_fields(lines("姓名：张三", "住址：某路1号"))
        assert result.filled_count() >= 2


class TestExtractedFieldsHelpers:
    def test_as_row_follows_key_order(self) -> None:
        fields = ExtractedFields(values={"a": "1", "b": "2"})
        assert fields.as_row(["b", "a", "c"]) == ["2", "1", ""]

    def test_get_missing_returns_empty(self) -> None:
        assert ExtractedFields().get("name") == ""


class TestRegistry:
    def test_every_kind_is_documented(self) -> None:
        """每个字段都要有取值方式，避免新增字段忘记声明。"""
        for key, spec in FIELD_REGISTRY.items():
            assert isinstance(spec.kind, FieldKind), key

    def test_label_lookup_falls_back_to_key(self) -> None:
        assert field_label("name") == "姓名"
        assert field_label("自定义键") == "自定义键"

    def test_synonyms_sorted_by_length_desc(self) -> None:
        """长标签先匹配，否则「有效期至」会被「有效期」截断。"""
        synonyms = FIELD_REGISTRY["valid_to"].all_synonyms
        assert list(synonyms) == sorted(synonyms, key=len, reverse=True)


class TestExtractValidityRange:
    def test_returns_date_objects(self) -> None:
        start, end = extract_validity_range(
            lines("有效期自2020年05月01日", "有效期至2025年05月01日")
        )
        assert start.isoformat() == "2020-05-01"
        assert end.isoformat() == "2025-05-01"

    def test_falls_back_to_date_hits(self) -> None:
        """没有明确标签时，退到日期打分取最晚的日期作为到期日。"""
        _start, end = extract_validity_range(lines("截止 2025年12月31日"))
        assert end is not None
        assert end.year == 2025


def placed(*items: tuple[str, float, float]) -> list[OcrLine]:
    """按左上角坐标放文本框，宽高按字数估算，用来模拟真实 OCR 框。"""
    result: list[OcrLine] = []
    for text, left, top in items:
        width = max(28.0, len(text) * 18.0)
        result.append(
            OcrLine(text=text, score=1.0, rect=Rect(left, top, left + width, top + 22.0))
        )
    return result


class TestLayoutExtraction:
    """真实证件上标签和值不在同一个框里。"""

    def test_split_label_on_safety_certificate(self) -> None:
        """安全证把「姓」「名：…」拆成两个框，有效期的终止日在下一行。"""
        result = extract_fields(
            placed(
                ("建筑施工企业项目负责人", 80, 40),
                ("安全生产考核合格证书", 80, 70),
                ("编号：", 80, 110),
                ("川建安B（2018）3021818", 180, 110),
                ("姓", 40, 160),
                ("名：田立维", 120, 160),
                ("性", 40, 200),
                ("别：男", 120, 200),
                ("出", 40, 240),
                ("生", 70, 240),
                ("年", 100, 240),
                ("月：1985年05月20日", 140, 240),
                ("企", 40, 280),
                ("业", 70, 280),
                ("名", 110, 280),
                ("名称：星阑云枢智能科技", 150, 280),
                ("职", 40, 320),
                ("务：项目负责人（项目经理）", 120, 320),
                ("有", 40, 360),
                ("效", 80, 360),
                ("期：2024年02月18日", 120, 360),
                ("至", 360, 360),
                ("2027年03月19日", 400, 360),
            )
        )
        assert result.get("name") == "田立维"
        assert result.get("gender") == "男"
        assert result.get("birth_date") == "1985-05-20"
        assert result.get("employer") == "星阑云枢智能科技"
        assert result.get("position") == "项目负责人(项目经理)"
        assert result.get("cert_no") == "川建安B(2018)3021818"
        assert result.get("valid_from") == "2024-02-18"
        assert result.get("valid_to") == "2027-03-19"
        assert result.get("cert_name") == "建筑施工企业项目负责人安全生产考核合格证书"

    def test_two_column_title_certificate(self) -> None:
        """职称证左右两列，值在标签右侧；说明文字里的「持证人」不能当成姓名。"""
        result = extract_fields(
            placed(
                ("姓", 40, 80),
                ("名", 120, 80),
                ("王祥", 240, 78),
                ("专业系列", 420, 80),
                ("电力工程技术", 560, 78),
                ("性", 40, 140),
                ("别", 120, 140),
                ("男", 240, 138),
                ("职称名称", 420, 140),
                ("高级工程师", 560, 138),
                ("出生地点", 40, 200),
                ("云南省", 240, 198),
                ("授予时间", 420, 200),
                ("2022年12月31日", 560, 198),
                ("身份证号", 40, 260),
                ("532201194605336033", 180, 258),
                ("明持证人已履行并通过国家电网", 700, 160),
                ("编", 700, 320),
                ("号：", 760, 320),
                ("GW24202201110016", 820, 318),
            )
        )
        assert result.get("name") == "王祥"
        assert result.get("gender") == "男"
        assert result.get("major") == "电力工程技术"
        assert result.get("title") == "高级工程师"
        assert result.get("grant_date") == "2022-12-31"
        assert result.get("id_card") == "532201194605336033"
        assert result.get("birth_date") == ""
        assert result.get("cert_no") == "GW24202201110016"

    def test_value_sits_above_the_label(self) -> None:
        """质检证的值写在标签右上方，发证日期里夹着顿号，背面写着有效期 5 年。"""
        result = extract_fields(
            placed(
                ("倩倩", 220, 180),
                ("姓名：", 40, 192),
                ("输电线路", 220, 230),
                ("专", 40, 242),
                ("业", 90, 242),
                ("513822198802160221", 180, 280),
                ("身份证号：", 40, 292),
                ("四川电川送变电建设公司", 200, 330),
                ("工作单位！", 40, 342),
                ("发证日期：2024，年10月15日", 40, 400),
                ("证书：", 360, 400),
                ("（川XL）第2024063号", 460, 400),
                ("4.本资格证书有效期5年", 360, 250),
            )
        )
        assert result.get("name") == "倩倩"
        assert result.get("major") == "输电线路"
        assert result.get("id_card") == "513822198802160221"
        assert result.get("employer") == "四川电川送变电建设公司"
        assert result.get("issue_date") == "2024-10-15"
        assert result.get("cert_no") == "(川XL)第2024063号"
        assert result.get("valid_period") == "5年"
        assert result.get("valid_to") == "2029-10-15"

    def test_id_card_fragments_and_wrapped_address(self) -> None:
        result = extract_fields(
            placed(
                ("名", 20, 30),
                ("田立维", 70, 28),
                ("性别男民族汉", 20, 70),
                ("出生1985年5月20日", 20, 110),
                ("佳址", 20, 150),
                ("成都市成华区崔家店北一", 80, 148),
                ("路5号", 80, 176),
                ("公民身份号码", 20, 220),
                ("50023015730330373X", 160, 218),
                ("有效期限", 20, 270),
                ("2013.01.31-2033.01.31", 140, 268),
            )
        )
        assert result.get("name") == "田立维"
        assert result.get("gender") == "男"
        assert result.get("birth_date") == "1985-05-20"
        assert result.get("address") == "成都市成华区崔家店北一路5号"
        assert result.get("id_card") == "50023015730330373X"
        assert result.get("valid_from") == "2013-01-31"
        assert result.get("valid_to") == "2033-01-31"

    def test_builder_use_period_and_major_period(self) -> None:
        result = extract_fields(
            placed(
                ("姓", 40, 80),
                ("名：田立维", 110, 80),
                ("注册专业：机电工程（有效期：2021-10-09至2024-10-08）", 40, 160),
                ("使用有效期：2024年06月27日", 400, 40),
                ("2024年10月08日", 460, 70),
            )
        )
        assert result.get("name") == "田立维"
        assert result.get("major") == "机电工程"
        assert result.get("valid_from") == "2021-10-09"
        assert result.get("valid_to") == "2024-10-08"
        assert not result.get("valid_period").endswith(")")
        assert result.get("use_valid_from") == "2024-06-27"
        assert result.get("use_valid_to") == "2024-10-08"

    def test_social_security_footnote_company(self) -> None:
        result = extract_fields(
            placed(
                ("参保人姓名：倩倩", 40, 40),
                ("性别：女", 240, 40),
                ("社会保障号码：515822198802160221", 400, 40),
                ("参保单位编号", 40, 90),
                ("说明：1.表中单位编号对应的单位名称为：10010003202：", 40, 400),
                ("四川电设有变电建设有限公司", 40, 430),
            )
        )
        assert result.get("name") == "倩倩"
        assert result.get("gender") == "女"
        assert result.get("id_card") == "515822198802160221"
        assert result.get("employer") == "四川电设有变电建设有限公司"

    def test_sentence_does_not_supply_the_holder_name(self) -> None:
        result = extract_fields(lines("本证书仅证明持证人专业资格能力。"))
        assert result.get("name") == ""
        assert result.get("major") == ""

    def test_overlapping_certificate_number_beats_the_signature(self) -> None:
        """号码框压在「号」上时，仍取号码，不取下面的签名。"""
        result = extract_fields(
            placed(
                ("编", 100, 100),
                ("号：", 180, 100),
                ("GW24202201110016", 210, 96),
                ("祥祥", 220, 150),
            )
        )
        assert result.get("cert_no") == "GW24202201110016"

    def test_overlapping_company_label_still_merges(self) -> None:
        """「名称」压在「名」上时，仍然拼成企业名称。"""
        result = extract_fields(
            [
                OcrLine("企业名", 1.0, Rect(76, 386, 151, 408)),
                OcrLine("名称：星阑云枢智能科技", 1.0, Rect(140, 382, 420, 404)),
            ]
        )
        assert result.get("employer") == "星阑云枢智能科技"

    def test_name_skips_another_label_on_the_right(self) -> None:
        """右侧若是别的字段标签，姓名改取标签下方的人名。"""
        result = extract_fields(placed(("姓名：", 40, 40), ("专业：", 160, 40), ("倩倩", 160, 80)))
        assert result.get("name") == "倩倩"

    def test_name_written_above_the_label_line(self) -> None:
        """质检证：人名在「姓名」右上方，正下方紧挨的是「专业」。"""
        result = extract_fields(
            [
                OcrLine("职条件。", 1.0, Rect(600, 371, 700, 408)),
                OcrLine("倩倩", 1.0, Rect(286, 382, 350, 421)),
                OcrLine("姓名：", 1.0, Rect(82, 400, 208, 436)),
                OcrLine("输电线路", 1.0, Rect(262, 433, 370, 469)),
                OcrLine("专业：", 1.0, Rect(82, 445, 211, 484)),
                OcrLine("513822198802160221", 1.0, Rect(214, 481, 442, 516)),
                OcrLine("身份证号：", 1.0, Rect(85, 495, 207, 530)),
            ]
        )
        assert result.get("name") == "倩倩"
        assert result.get("major") == "输电线路"
        assert result.get("id_card") == "513822198802160221"

    def test_gender_keeps_only_the_second_character(self) -> None:
        """安全证：「性」被并进左边的框，性别行只剩「别：男」。"""
        result = extract_fields(
            placed(
                ("姓性", 73, 273),
                ("名：田负立", 154, 275),
                ("别：男", 154, 312),
            )
        )
        assert result.get("name") == "田负立"
        assert result.get("gender") == "男"

    def test_bare_bie_without_gender_is_not_a_label(self) -> None:
        """「别：注意」不是性别。残缺标签只接受男或女。"""
        result = extract_fields(placed(("别：注意", 40, 40),))
        assert result.get("gender") == ""

