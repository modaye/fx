"""
FX 启动前注册码门禁（依赖 workspace 包 ``fx-license``）。
"""

from __future__ import annotations

import os
from dataclasses import dataclass
from datetime import date, datetime, timezone
from pathlib import Path

from fx.paths import get_app_data_dir
from fx_license import (
    ValidationResult,
    check_stored_license,
    device_fingerprint,
    license_file_path,
    save_license,
    validate_license_code,
)


def skip_license_check() -> bool:
    """开发调试：环境变量 ``FX_SKIP_LICENSE=1`` 时跳过校验。"""
    return os.environ.get("FX_SKIP_LICENSE", "").strip().lower() in (
        "1",
        "true",
        "yes",
        "on",
    )


def license_storage_path() -> Path:
    """已激活注册码存储路径（``.fx/license.json``）。"""
    return license_file_path(get_app_data_dir())


def current_license_status() -> ValidationResult:
    """校验本地已保存的注册码。"""
    return check_stored_license(license_storage_path())


@dataclass(frozen=True, slots=True)
class LicenseSummary:
    """
    「关于」对话框用的授权概况。

    ``expires_at`` 只有在能读出注册码载荷时才有值——注册码损坏、设备不匹配或
    尚未激活时为 ``None``，此时 ``state`` 说明具体原因。
    """

    state: str
    """``active`` | ``expired`` | ``inactive`` | ``invalid`` | ``dev_skip``"""

    expires_at: date | None = None
    days_left: int | None = None
    """距到期日的剩余天数（含当天为 0）；已过期时为负数。"""

    def headline(self) -> str:
        """一句话说明，供「关于」直接展示。"""
        if self.state == "dev_skip":
            return "开发模式（已跳过授权校验）"
        if self.state == "inactive":
            return "尚未激活"
        if self.state == "invalid":
            return "注册码无效或与当前设备不匹配"
        if self.expires_at is None:
            return "已激活"
        if self.state == "expired":
            return f"已到期（{self.expires_at.isoformat()}）"
        if self.days_left is not None and self.days_left <= EXPIRY_WARNING_DAYS:
            return f"有效，{self.expires_at.isoformat()} 到期（剩余 {self.days_left} 天）"
        return f"有效，{self.expires_at.isoformat()} 到期"


EXPIRY_WARNING_DAYS = 30
"""剩余天数不超过该值时，在「关于」中提示即将到期。"""


def license_summary(*, today: date | None = None) -> LicenseSummary:
    """
    汇总当前授权状态，供「关于」对话框展示到期时间。

    Args:
        today: 用于计算剩余天数，默认取本机日期；测试可注入固定值。
    """
    if skip_license_check():
        return LicenseSummary(state="dev_skip")

    result = current_license_status()
    reference = today or datetime.now(timezone.utc).astimezone().date()
    expires = result.expires_at

    if expires is None:
        # 没有载荷：区分「从未激活」与「激活文件存在但已损坏 / 注册码不可解析」。
        if not result.ok and "尚未激活" in result.message:
            state = "inactive" if _license_file_absent() else "invalid"
        else:
            state = "invalid"
        return LicenseSummary(state=state)

    days_left = (expires - reference).days
    state = "active" if result.ok else "expired"
    if state == "active" and days_left < 0:
        # 理论上不会发生（校验会把过期判为失败），保险起见按过期处理。
        state = "expired"
    return LicenseSummary(state=state, expires_at=expires, days_left=days_left)


def _license_file_absent() -> bool:
    """激活文件是否确实不存在（用于区分「未激活」与「文件损坏」）。"""
    try:
        return not license_storage_path().is_file()
    except OSError:
        return False


def activate_license_code(code: str) -> ValidationResult:
    """校验并保存注册码；成功时写入 ``license.json``。"""
    result = validate_license_code(code)
    if result.ok:
        save_license(license_storage_path(), code, result)
    return result


__all__ = [
    "EXPIRY_WARNING_DAYS",
    "LicenseSummary",
    "activate_license_code",
    "current_license_status",
    "device_fingerprint",
    "license_storage_path",
    "license_summary",
    "skip_license_check",
]