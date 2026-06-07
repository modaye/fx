"""
注册码编解码与 HMAC 校验。
"""

from __future__ import annotations

import base64
import hmac
import json
from dataclasses import dataclass
from datetime import date

from fx_license._secret import license_hmac_secret
from fx_license.device import device_fingerprint
from fx_license.payload import (
    LICENSE_PREFIX,
    LicensePayload,
    canonical_payload_bytes,
    is_expired,
)


@dataclass(frozen=True, slots=True)
class ValidationResult:
    """校验结果。"""

    ok: bool
    message: str = ""
    payload: LicensePayload | None = None

    @property
    def expires_at(self) -> date | None:
        return None if self.payload is None else self.payload.expires_at


def _b64url_encode(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).decode("ascii").rstrip("=")


def _b64url_decode(text: str) -> bytes:
    pad = "=" * (-len(text) % 4)
    return base64.urlsafe_b64decode(text + pad)


def _sign(payload: LicensePayload) -> bytes:
    key = license_hmac_secret()
    return hmac.new(key, canonical_payload_bytes(payload), "sha256").digest()


def issue_license_code(device_id: str, expires_at: date) -> str:
    """
    为指定设备码签发注册码（开发者侧）。

    Args:
        device_id: 32 位设备指纹（大小写不敏感）。
        expires_at: 到期日（含当天仍有效）。
    """
    normalized = device_id.strip().upper()
    if len(normalized) != 32:
        msg = "设备码须为 32 位十六进制字符串"
        raise ValueError(msg)
    payload = LicensePayload(device_id=normalized, expires_at=expires_at)
    body = _b64url_encode(canonical_payload_bytes(payload))
    sig = _b64url_encode(_sign(payload))
    return f"{LICENSE_PREFIX}-{body}.{sig}"


def parse_license_code(code: str) -> tuple[LicensePayload, bytes] | None:
    """解析注册码字符串；格式或签名无效时返回 ``None``。"""
    text = code.strip()
    if not text.upper().startswith(f"{LICENSE_PREFIX}-"):
        return None
    rest = text[len(LICENSE_PREFIX) + 1 :]
    if "." not in rest:
        return None
    body_part, sig_part = rest.rsplit(".", 1)
    try:
        raw_json = _b64url_decode(body_part)
        sig = _b64url_decode(sig_part)
        data = json.loads(raw_json.decode("utf-8"))
    except (ValueError, json.JSONDecodeError, UnicodeDecodeError):
        return None
    if not isinstance(data, dict):
        return None
    payload = LicensePayload.from_dict(data)
    if payload is None:
        return None
    expected = _sign(payload)
    if not hmac.compare_digest(expected, sig):
        return None
    return payload, sig


def validate_license_code(
    code: str,
    *,
    device_id: str | None = None,
) -> ValidationResult:
    """
    校验注册码：格式、签名、设备绑定、有效期。

    ``device_id`` 默认取本机指纹。
    """
    parsed = parse_license_code(code)
    if parsed is None:
        return ValidationResult(False, "注册码无效或已被篡改")
    payload, _sig = parsed
    expected_device = (device_id or device_fingerprint()).strip().upper()
    if payload.device_id != expected_device:
        return ValidationResult(False, "注册码与当前设备不匹配")
    if is_expired(payload.expires_at):
        return ValidationResult(
            False,
            f"注册码已于 {payload.expires_at.isoformat()} 到期",
            payload=payload,
        )
    return ValidationResult(
        True,
        f"有效，到期日 {payload.expires_at.isoformat()}",
        payload=payload,
    )


__all__ = [
    "ValidationResult",
    "issue_license_code",
    "parse_license_code",
    "validate_license_code",
]
