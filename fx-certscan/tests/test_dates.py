"""日期抽取的单元测试：中文日期、区间、打分与候选选择。"""

from __future__ import annotations

from datetime import date

import pytest

from fx_certscan.dates import (
    extract_date_hits,
    has_long_term_marker,
    normalize_text,
    pick_expiry_candidate,
)
from fx_certscan.types import OcrLine, Rect


def line(text: str, top: float = 0.0, height: float = 30.0) -> OcrLine:
    """构造一行 OCR 结果，便于按版面布局拼测试数据。"""
    return OcrLine(text=text, score=0.95, rect=Rect(0.0, top, 400.0, top + height))


def test_normalize_text_converts_fullwidth_and_fixes_digits() -> None:
    """全角转半角，并修正数字串中的 O→0、l→1。"""
    assert normalize_text("２０２５年１２月３１日") == "2025年12月31日"
    assert normalize_text("2O25") == "2025"
    # 数字串内部的 l 与末尾的 l 都要纠正（OCR 常见混淆）
    assert normalize_text("2l25") == "2125"
    assert normalize_text("202l") == "2021"


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        ("有效期至：2025年12月31日", date(2025, 12, 31)),
        ("有效期至 2025-12-31", date(2025, 12, 31)),
        ("截止日期：2025.12.31", date(2025, 12, 31)),
        ("有效日期2025/12/31", date(2025, 12, 31)),
        ("有效期至：20251231", date(2025, 12, 31)),
    ],
)
def test_extract_simple_expiry_dates(raw: str, expected: date) -> None:
    """常见「有效期至」写法都能抽到正确日期。"""
    hits, _ = extract_date_hits([line(raw)])

    assert any(h.value == expected for h in hits)


def test_chinese_numerals_date() -> None:
    """中文数字年份：二〇二五年十二月三十一日。"""
    hits, _ = extract_date_hits([line("有效期至二〇二五年十二月三十一日")])

    assert any(h.value == date(2025, 12, 31) for h in hits)


def test_chinese_numerals_with_ocr_duplicate_zero() -> None:
    """OCR 常把「〇」重复识别，应能纠正为正确年份。"""
    hits, _ = extract_date_hits([line("二〇二〇年五月一日")])

    assert any(h.value.year == 2020 for h in hits)


def test_year_month_only_uses_month_end() -> None:
    """只有年月时取当月最后一天（保守，不提前放过）。"""
    hits, _ = extract_date_hits([line("有效期至：2025年2月")])

    assert any(h.value == date(2025, 2, 28) for h in hits)


def test_issue_date_gets_negative_score() -> None:
    """「发证日期」旁的日期不应被当成到期日。"""
    lines = [
        line("发证日期：2020年05月01日", top=0),
        line("有效期至：2025年12月31日", top=40),
    ]
    hits, _ = extract_date_hits(lines)

    issue = next(h for h in hits if h.value == date(2020, 5, 1))
    expiry = next(h for h in hits if h.value == date(2025, 12, 31))

    assert issue.score < expiry.score
    assert expiry.score > 0


def test_range_picks_end_as_expiry() -> None:
    """「2020-01-01 至 2025-12-31」应把终点判为到期日。"""
    hits, _ = extract_date_hits([line("有效期限：2020年01月01日至2025年12月31日")])

    end = next(h for h in hits if h.value == date(2025, 12, 31))
    start = next(h for h in hits if h.value == date(2020, 1, 1))

    assert end.strong_expiry is True
    assert end.score > start.score


def test_pick_expiry_prefers_latest_when_both_positive() -> None:
    """双重有效期场景：两个日期都有分时取较晚（失效更晚的那个才需要比较？）"""
    lines = [
        line("总有效期至：2030年12月31日", top=0),
        line("定期登记有效期至：2026年06月30日", top=40),
    ]
    hits, _ = extract_date_hits(lines)
    picked = pick_expiry_candidate(hits)

    assert picked is not None
    # 两个都是强势到期日，分数相同 → 取更晚的日期
    assert picked.value == date(2030, 12, 31)


def test_long_term_marker_detected() -> None:
    """「长期有效」「永久」等字样要被识别出来。"""
    lines = [line("本证书长期有效")]
    assert has_long_term_marker(lines) is True

    lines2 = [line("有效期至：2025年12月31日")]
    assert has_long_term_marker(lines2) is False


def test_no_date_returns_empty() -> None:
    """没有日期时返回空列表。"""
    hits, has_long = extract_date_hits([line("某某行业协会")])
    assert hits == []
    assert has_long is False


@pytest.mark.parametrize(
    "text",
    [
        "证书编号：PX20240110",
        "统一社会信用代码：AQ2024099887",
        "证号 TZ2023110045",
    ],
)
def test_certificate_code_is_not_treated_as_date(text: str) -> None:
    """
    紧跟字母前缀的连续数字是编号，不能当成日期。

    这类误判会让「本来没有日期」的证件被判成已过期，属于严重错误。
    """
    hits, _ = extract_date_hits([line(text)])

    assert hits == []


def test_plain_compact_date_still_parsed() -> None:
    """没有字母前缀时，紧凑写法仍应识别为日期。"""
    hits, _ = extract_date_hits([line("有效期至 20251231")])

    assert any(h.value == date(2025, 12, 31) for h in hits)


def test_code_like_digits_do_not_block_real_date() -> None:
    """编号与真实日期同时存在时，只取真实日期。"""
    hits, _ = extract_date_hits(
        [line("证书编号：PX20240110"), line("有效期至：2025年12月31日", top=40)]
    )

    assert [h.value for h in hits] == [date(2025, 12, 31)]
