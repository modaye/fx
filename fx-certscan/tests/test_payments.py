"""缴费月份抽取与「近 N 个月连续缴费」判定。"""

from __future__ import annotations

from datetime import date

import pytest

from fx_certscan.payments import (
    DEFAULT_REQUIRED_MONTHS,
    MONTHS_SOURCE_IMAGE,
    MONTHS_SOURCE_TABLE,
    MONTHS_SOURCE_TEXT,
    PaymentBase,
    PaymentCoverage,
    PaymentWindow,
    YearMonth,
    check_recent_payments,
    collect_payment_months,
    extract_payment_months,
    extract_print_month,
    months_before,
    required_window,
)


class TestYearMonth:
    def test_code_is_zero_padded(self) -> None:
        assert YearMonth(2026, 9).code == "202609"

    def test_shift_crosses_year_boundary(self) -> None:
        assert YearMonth(2026, 1).shift(-1) == YearMonth(2025, 12)
        assert YearMonth(2026, 12).shift(1) == YearMonth(2027, 1)
        assert YearMonth(2026, 3).shift(-14) == YearMonth(2025, 1)

    def test_rejects_invalid_month(self) -> None:
        with pytest.raises(ValueError):
            YearMonth(2026, 13)

    def test_ordering_is_chronological(self) -> None:
        assert YearMonth(2025, 12) < YearMonth(2026, 1)


class TestMonthsBefore:
    def test_returns_ascending_window(self) -> None:
        """窗口按时间正序，且不含基准月本身。"""
        assert months_before(YearMonth(2026, 10), 3) == (
            YearMonth(2026, 7),
            YearMonth(2026, 8),
            YearMonth(2026, 9),
        )

    def test_clamps_invalid_count(self) -> None:
        """月数非法时退回默认值，避免生成空窗口或无限循环。"""
        assert len(months_before(YearMonth(2026, 10), 0)) == DEFAULT_REQUIRED_MONTHS
        assert len(months_before(YearMonth(2026, 10), -5)) == DEFAULT_REQUIRED_MONTHS


class TestExtractPaymentMonths:
    def test_reads_compact_codes(self) -> None:
        text = "缴费月份\n202607 202608 202609"
        assert extract_payment_months(text) == [
            YearMonth(2026, 7),
            YearMonth(2026, 8),
            YearMonth(2026, 9),
        ]

    def test_reads_separated_and_dotted_forms(self) -> None:
        text = "2026-07 缴纳 2026/08 缴纳 2026.09 缴纳"
        assert len(extract_payment_months(text)) == 3

    def test_deduplicates(self) -> None:
        assert extract_payment_months("202607 202607 202608") == [
            YearMonth(2026, 7),
            YearMonth(2026, 8),
        ]

    def test_ignores_full_dates(self) -> None:
        """完整日期（2026-10-10、2026年10月10日）不能被当成月份。"""
        assert extract_payment_months("打印时间：2026-10-10") == []
        assert extract_payment_months("打印时间：2026年10月10日") == []

    def test_reads_chinese_year_month_without_day(self) -> None:
        """「2026年9月」这种写法要能读出，且单月不补零也能认。"""
        assert extract_payment_months("缴费月份 2026年9月 2026年10月") == [
            YearMonth(2026, 9),
            YearMonth(2026, 10),
        ]

    def test_ignores_amount_glued_to_month(self) -> None:
        """
        OCR 行拼接会造出 1835.04202609 这种粘连。

        金额先被剔除，月份仍应读出，否则整份证明会被误判为「待核对」。
        """
        assert extract_payment_months("1835.04202609") == [YearMonth(2026, 9)]

    def test_ignores_id_numbers(self) -> None:
        """身份证号、缴费基数里的长数字串不应产生月份。"""
        text = "社会保障号码：500101199207075335 缴费基数 22938 累计 135"
        assert extract_payment_months(text) == []


class TestExtractPrintMonth:
    @pytest.mark.parametrize(
        ("text", "expected"),
        [
            ("打印时间：2026年10月10日", YearMonth(2026, 10)),
            ("打印日期: 2026-10-10", YearMonth(2026, 10)),
            ("开具日期：2026年3月1日", YearMonth(2026, 3)),
            ("出具日期：2026/12/31", YearMonth(2026, 12)),
        ],
    )
    def test_reads_keywords(self, text: str, expected: YearMonth) -> None:
        assert extract_print_month(text) == expected

    def test_returns_none_without_keyword(self) -> None:
        """只有日期没有「打印/开具」字样时不给基准月，交由调用方用今天兜底。"""
        assert extract_print_month("2026年10月10日") is None


class TestRequiredWindow:
    def test_including_current_ends_at_base(self) -> None:
        """含当月时，窗口以基准月结尾。"""
        assert required_window(YearMonth(2026, 11), 3, include_current=True) == (
            YearMonth(2026, 9),
            YearMonth(2026, 10),
            YearMonth(2026, 11),
        )


class TestCollectPaymentMonths:
    def test_table_column_wins_and_merges_images(self) -> None:
        """表格列非空时来源记为 Word 表格，同时并入图片里读到的月份。"""
        months, source = collect_payment_months(
            "正文里还有 202601",
            structured_months=[YearMonth(2026, 9)],
            image_texts=["202610\n有效期至2026年12月31日"],
        )

        assert source == MONTHS_SOURCE_TABLE
        assert months == (YearMonth(2026, 9), YearMonth(2026, 10))

    def test_image_ocr_skips_validity_lines(self) -> None:
        """图片来源会丢掉「有效期」那一行，避免把到期日当成缴费月。"""
        months, source = collect_payment_months(
            "",
            image_texts=["202609\n有效期至202611"],
        )

        assert source == MONTHS_SOURCE_IMAGE
        assert months == (YearMonth(2026, 9),)

    def test_generic_fallback_when_nothing_else_matched(self) -> None:
        months, source = collect_payment_months("缴费明细\n2026年9月")

        assert source == MONTHS_SOURCE_TEXT
        assert months == (YearMonth(2026, 9),)


class TestCheckRecentPayments:
    def test_default_window_excludes_current_month(self) -> None:
        """
        默认基准是扫描当天，且**不包含当月**。

        历史缺陷：界面上写「不包含本月」，实现却按包含当月算，
        导致一份 8/9/10 月齐全的证明被判缺缴 11 月。
        """
        coverage = check_recent_payments(
            "打印时间：2026年10月10日\n202608 202609 202610",
            today=date(2026, 11, 11),
        )

        assert coverage is not None
        assert coverage.base_month == YearMonth(2026, 11)
        assert coverage.required == (
            YearMonth(2026, 8),
            YearMonth(2026, 9),
            YearMonth(2026, 10),
        )
        assert coverage.satisfied is True
        assert coverage.base is PaymentBase.TODAY
        assert coverage.include_current is False
        assert coverage.source == MONTHS_SOURCE_TEXT

    def test_including_current_month_is_opt_in(self) -> None:
        """需要覆盖到本月时显式打开，窗口以基准月结尾。"""
        coverage = check_recent_payments(
            "202609 202610 202611",
            today=date(2026, 11, 11),
            include_current=True,
        )

        assert coverage is not None
        assert coverage.required == (
            YearMonth(2026, 9),
            YearMonth(2026, 10),
            YearMonth(2026, 11),
        )
        assert coverage.include_current is True
        assert coverage.satisfied

    def test_print_month_base_without_current_is_optional(self) -> None:
        """
        可选口径：基准取打印月，且不含打印当月。

        当月社保通常尚未入账，这个口径用来避免月初的证明被误判为缺缴。
        """
        coverage = check_recent_payments(
            "打印时间：2026年10月10日\n202607 202608 202609",
            today=date(2026, 11, 10),
            window=PaymentWindow.PRINT_EXCLUDING,
        )

        assert coverage is not None
        assert coverage.base_month == YearMonth(2026, 10)
        assert coverage.required == (
            YearMonth(2026, 7),
            YearMonth(2026, 8),
            YearMonth(2026, 9),
        )
        assert coverage.satisfied

    @pytest.mark.parametrize(
        ("base", "include_current", "expected"),
        [
            (PaymentBase.TODAY, False, (YearMonth(2026, 8), YearMonth(2026, 9), YearMonth(2026, 10))),
            (PaymentBase.TODAY, True, (YearMonth(2026, 9), YearMonth(2026, 10), YearMonth(2026, 11))),
            (PaymentBase.PRINT_MONTH, False, (YearMonth(2026, 7), YearMonth(2026, 8), YearMonth(2026, 9))),
            (PaymentBase.PRINT_MONTH, True, (YearMonth(2026, 8), YearMonth(2026, 9), YearMonth(2026, 10))),
        ],
    )
    def test_two_axes_cover_four_windows(
        self,
        base: PaymentBase,
        include_current: bool,
        expected: tuple[YearMonth, ...],
    ) -> None:
        """基准月 × 是否含当月 的四组合各自给出正确窗口。"""
        coverage = check_recent_payments(
            "打印时间：2026年10月10日\n202601",
            today=date(2026, 11, 11),
            base=base,
            include_current=include_current,
        )

        assert coverage is not None
        assert coverage.required == expected

    def test_payment_window_kept_as_legacy_alias(self) -> None:
        """旧的 ``window=`` 参数仍生效，与两个轴表达等价。"""
        via_window = check_recent_payments(
            "202609 202610 202611",
            today=date(2026, 11, 11),
            window=PaymentWindow.TODAY_INCLUDING,
        )
        via_axes = check_recent_payments(
            "202609 202610 202611",
            today=date(2026, 11, 11),
            base=PaymentBase.TODAY,
            include_current=True,
        )

        assert via_window is not None and via_axes is not None
        assert via_window.required == via_axes.required

    def test_missing_month_is_reported(self) -> None:
        coverage = check_recent_payments(
            "202608 202609",
            today=date(2026, 11, 11),
        )

        assert coverage is not None
        assert coverage.satisfied is False
        assert coverage.missing == (YearMonth(2026, 10),)
        assert "缺少 2026-10" in coverage.describe()

    def test_today_is_the_base_without_print_date(self) -> None:
        coverage = check_recent_payments("202608 202609 202610", today=date(2026, 11, 5))

        assert coverage is not None
        assert coverage.base_month == YearMonth(2026, 11)
        assert coverage.satisfied

    def test_returns_none_when_no_months(self) -> None:
        """完全找不到缴费月份时必须返回 ``None``，由调用方判为待核对。"""
        assert check_recent_payments("基本养老保险证明", today=date(2026, 11, 5)) is None

    def test_required_months_is_configurable(self) -> None:
        coverage = check_recent_payments(
            "打印时间：2026年10月10日\n202605 202606 202607 202608 202609",
            today=date(2026, 11, 10),
            required_months=5,
            window=PaymentWindow.PRINT_EXCLUDING,
        )

        assert coverage is not None
        assert len(coverage.required) == 5
        assert coverage.satisfied

    def test_describe_mentions_window_and_latest_record(self) -> None:
        """判定依据里要写清口径与最新记录，方便人工复核。"""
        coverage = PaymentCoverage(
            base_month=YearMonth(2026, 10),
            required=(YearMonth(2026, 7),),
            present=(YearMonth(2026, 7),),
            missing=(),
            latest_recorded=YearMonth(2026, 9),
        )

        text = coverage.describe()
        assert "2026-09" in text
        assert "不含当月" in text


class TestPaymentWindowCompat:
    """旧的四选一枚举与新两个轴必须无损互转。"""

    @pytest.mark.parametrize("window", list(PaymentWindow))
    def test_roundtrip(self, window: PaymentWindow) -> None:
        base, include_current = window.to_parts()
        assert PaymentWindow.from_parts(base, include_current) is window

    def test_base_property(self) -> None:
        assert PaymentWindow.TODAY_INCLUDING.base is PaymentBase.TODAY
        assert PaymentWindow.PRINT_EXCLUDING.base is PaymentBase.PRINT_MONTH
