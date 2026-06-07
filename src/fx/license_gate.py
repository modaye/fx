"""
FX 启动前注册码门禁（依赖 workspace 包 ``fx-license``）。
"""

from __future__ import annotations

import os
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


def activate_license_code(code: str) -> ValidationResult:
    """校验并保存注册码；成功时写入 ``license.json``。"""
    result = validate_license_code(code)
    if result.ok:
        save_license(license_storage_path(), code, result)
    return result


def ensure_license_for_startup() -> bool:
    """
    启动门禁：已激活且有效则 ``True``；否则弹出激活对话框。

    用户取消或校验失败时返回 ``False``（调用方应退出进程）。
    """
    if skip_license_check():
        return True
    if current_license_status().ok:
        return True
    from fx.ui.dialogs.license_activation_dialog import LicenseActivationDialog

    dlg = LicenseActivationDialog()
    from PySide6.QtWidgets import QDialog

    return dlg.run() == int(QDialog.DialogCode.Accepted) and dlg.activated


__all__ = [
    "activate_license_code",
    "current_license_status",
    "device_fingerprint",
    "ensure_license_for_startup",
    "license_storage_path",
    "skip_license_check",
]
