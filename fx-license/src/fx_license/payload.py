"""
注册码载荷结构与日期校验。
"""

from __future__ import annotations

import json
from dataclasses import dataclass
from datetime import date, datetime, timezone
from typing import Any

LICENSE_VERSION = 1
LICENSE_PREFIX = "FX1"


@dataclass(frozen=True, slots=True)
class LicensePayload:
    """注册码明文载荷。"""

    device_id: str
    expires_at: date
    version: int = LICENSE_VERSION

    def to_dict(self) -> dict[str, Any]:
        return {
            "v": self.version,
            "d": self.device_id.upper(),
            "exp": self.expires_at.isoformat(),
        }

    @classmethod
    def from_dict(cls, raw: dict[str, Any]) -> LicensePayload | None:
        try:
            version = int(raw.get("v", 0))
            device = str(raw.get("d", "")).strip().upper()
            exp_raw = str(raw.get("exp", "")).strip()
            expires = date.fromisoformat(exp_raw)
        except (TypeError, ValueError):
            return None
        if version != LICENSE_VERSION or len(device) != 32:
            return None
        return cls(device_id=device, expires_at=expires, version=version)


def canonical_payload_bytes(payload: LicensePayload) -> bytes:
    """签名用规范化 JSON（键序固定）。"""
    return json.dumps(payload.to_dict(), sort_keys=True, separators=(",", ":")).encode("utf-8")


def is_expired(expires_at: date, *, today: date | None = None) -> bool:
    """到期日按「含当天有效」：仅当今天晚于到期日时视为过期。"""
    ref = today or datetime.now(timezone.utc).astimezone().date()
    return ref > expires_at


__all__ = [
    "LICENSE_PREFIX",
    "LICENSE_VERSION",
    "LicensePayload",
    "canonical_payload_bytes",
    "is_expired",
]
