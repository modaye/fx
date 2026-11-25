"""「关于」中的授权到期信息：状态判定、剩余天数与文案。"""

from __future__ import annotations

import json
from collections.abc import Iterator
from datetime import date, timedelta
from pathlib import Path
from unittest.mock import patch

import pytest

from fx_license.codec import issue_license_code
from fx_license.device import device_fingerprint

from fx.license_gate import EXPIRY_WARNING_DAYS, LicenseSummary, license_summary


@pytest.fixture
def app_dir(tmp_path: Path) -> Iterator[Path]:
    """隔离的应用数据目录，并确保不处于开发跳过模式。"""
    directory = tmp_path / "appdata"
    directory.mkdir()
    with patch("fx.license_gate.get_app_data_dir", return_value=directory):
        with patch.dict("os.environ", {}, clear=False):
            import os

            os.environ.pop("FX_SKIP_LICENSE", None)
            yield directory


def _activate(days: int) -> None:
    """为当前设备签发并在隔离目录中激活一个注册码。"""
    from fx.license_gate import activate_license_code

    code = issue_license_code(device_fingerprint(), date.today() + timedelta(days=days))
    result = activate_license_code(code)
    assert result.ok, result.message


def test_inactive_when_no_license_file(app_dir: Path) -> None:
    """从未激活时应明确说明，而不是报「注册码无效」。"""
    summary = license_summary()

    assert summary.state == "inactive"
    assert summary.expires_at is None
    assert "尚未激活" in summary.headline()


def test_active_license_reports_expiry_date(app_dir: Path) -> None:
    """正常授权应给出到期日与剩余天数。"""
    _activate(365)

    summary = license_summary()

    assert summary.state == "active"
    assert summary.expires_at is not None
    assert summary.days_left is not None
    assert summary.days_left >= 360
    assert summary.expires_at.isoformat() in summary.headline()


def test_expiring_soon_is_highlighted(app_dir: Path) -> None:
    """剩余天数进入警戒范围时，文案要带上剩余天数提醒。"""
    _activate(EXPIRY_WARNING_DAYS - 5)

    summary = license_summary()

    assert summary.state == "active"
    assert summary.days_left is not None
    assert summary.days_left <= EXPIRY_WARNING_DAYS
    assert "剩余" in summary.headline()


def test_expired_license_is_reported(app_dir: Path) -> None:
    """把「今天」推到到期日之后，应判定为已到期。"""
    _activate(5)

    summary = license_summary(today=date.today() + timedelta(days=30))

    assert summary.state == "expired"
    assert summary.days_left is not None
    assert summary.days_left < 0
    assert "已到期" in summary.headline()


def test_dev_skip_mode(app_dir: Path) -> None:
    """开发模式跳过校验时应如实显示。"""
    import os

    os.environ["FX_SKIP_LICENSE"] = "1"
    try:
        summary = license_summary()
    finally:
        os.environ.pop("FX_SKIP_LICENSE", None)

    assert summary.state == "dev_skip"
    assert "开发模式" in summary.headline()


def test_corrupt_license_file_is_invalid_not_inactive(app_dir: Path) -> None:
    """激活文件存在但内容损坏时，应报无效而不是「尚未激活」。"""
    (app_dir / "license.json").write_text("{not json", encoding="utf-8")

    summary = license_summary()

    assert summary.state == "invalid"
    assert "无效" in summary.headline()


def test_license_for_other_device_is_invalid(app_dir: Path) -> None:
    """设备不匹配时同样按无效处理，且不应泄露到期日。"""
    code = issue_license_code("0" * 32, date.today() + timedelta(days=100))
    (app_dir / "license.json").write_text(
        json.dumps({"license_code": code}, ensure_ascii=False), encoding="utf-8"
    )

    summary = license_summary()

    assert summary.state == "invalid"
    assert summary.expires_at is None


@pytest.mark.parametrize(
    ("state", "expect_warning"),
    [
        ("active", False),
        ("expired", True),
        ("inactive", True),
        ("invalid", True),
    ],
)
def test_headline_marks_problem_states(state: str, expect_warning: bool) -> None:
    """非正常状态必须让用户一眼看出问题。"""
    summary = LicenseSummary(
        state="expired" if state == "expired" else state,
        expires_at=date(2026, 1, 1) if state == "expired" else None,
        days_left=-1 if state == "expired" else None,
    )

    headline = summary.headline()

    if expect_warning:
        assert any(word in headline for word in ("已到期", "尚未激活", "无效"))
