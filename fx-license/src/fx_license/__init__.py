"""
FX 离线注册码：设备指纹、签发、校验与本地存储。
"""

from __future__ import annotations

from fx_license.codec import ValidationResult, issue_license_code, validate_license_code
from fx_license.device import collect_device_parts, device_fingerprint
from fx_license.payload import LICENSE_PREFIX
from fx_license.storage import (
    check_stored_license,
    license_file_path,
    load_license_code,
    save_license,
)

__all__ = [
    "LICENSE_PREFIX",
    "ValidationResult",
    "check_stored_license",
    "collect_device_parts",
    "device_fingerprint",
    "issue_license_code",
    "license_file_path",
    "load_license_code",
    "save_license",
    "validate_license_code",
]
