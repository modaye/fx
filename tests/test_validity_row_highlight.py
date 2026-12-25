"""validity_row_highlight 服务：终止日期列与分级着色逻辑。"""

from __future__ import annotations

from datetime import date, timedelta

import pandas as pd
import pytest

from fx.features.certificates.domain.validity_row_highlight import (
    ValidityHighlightSettings,
    ValidityRowTier,
    classify_days_until_expiry,
    compute_row_validity_tiers,
    parse_cell_to_date,
    termination_column_indices,
)


def test_termination_column_indices() -> None:
    cols = ["名称", "有效终止日期", "备注"]
    assert termination_column_indices(cols, "终止日期") == [1]
    assert termination_column_indices(cols, "") == []


def test_classify_tiers() -> None:
    assert classify_days_until_expiry(-1, urgent_within_days=10, warn_within_days=30) == ValidityRowTier.EXPIRED
    assert classify_days_until_expiry(0, urgent_within_days=10, warn_within_days=30) == ValidityRowTier.URGENT
    assert classify_days_until_expiry(5, urgent_within_days=10, warn_within_days=30) == ValidityRowTier.URGENT
    assert classify_days_until_expiry(15, urgent_within_days=10, warn_within_days=30) == ValidityRowTier.WARN
    assert classify_days_until_expiry(40, urgent_within_days=10, warn_within_days=30) == ValidityRowTier.NONE


def test_compute_rows_fixed_today() -> None:
    today = date(2026, 6, 1)
    df = pd.DataFrame(
        {
            "有效终止日期": [
                today - timedelta(days=1),
                today,
                today + timedelta(days=15),
                today + timedelta(days=40),
            ],
        },
    )
    s = ValidityHighlightSettings(
        enabled=True,
        column_substring="终止日期",
        urgent_within_days=10,
        warn_within_days=30,
    )
    tiers = compute_row_validity_tiers(df, s, today=today)
    assert tiers == [
        ValidityRowTier.EXPIRED,
        ValidityRowTier.URGENT,
        ValidityRowTier.WARN,
        ValidityRowTier.NONE,
    ]


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        ("2026-05-01", date(2026, 5, 1)),
        ("2026-05-01 09:00:00", date(2026, 5, 1)),
        ("2026年5月1日", date(2026, 5, 1)),
        ("2026 年 5 月 1 日", date(2026, 5, 1)),
        (pd.Timestamp("2026-05-01"), date(2026, 5, 1)),
    ],
)
def test_parse_cell(raw: object, expected: date) -> None:
    assert parse_cell_to_date(raw) == expected
