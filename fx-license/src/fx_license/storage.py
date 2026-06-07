"""
本地已激活注册码存储。
"""

from __future__ import annotations

import json
from dataclasses import asdict, dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from fx_license.codec import ValidationResult, validate_license_code


@dataclass(frozen=True, slots=True)
class StoredLicense:
    """磁盘上保存的激活记录。"""

    license_code: str
    device_id: str
    expires_at: str
    activated_at: str


def license_file_path(base_dir: Path) -> Path:
    """默认激活文件：``<base_dir>/license.json``。"""
    return base_dir / "license.json"


def save_license(path: Path, code: str, result: ValidationResult) -> None:
    """在校验通过后写入激活文件。"""
    if not result.ok or result.payload is None:
        msg = "无法保存无效注册码"
        raise ValueError(msg)
    payload = result.payload
    record = StoredLicense(
        license_code=code.strip(),
        device_id=payload.device_id,
        expires_at=payload.expires_at.isoformat(),
        activated_at=datetime.now(timezone.utc).isoformat(),
    )
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(
        json.dumps(asdict(record), ensure_ascii=False, indent=2) + "\n",
        encoding="utf-8",
    )


def load_license_code(path: Path) -> str | None:
    """读取已保存的注册码；文件不存在或损坏时返回 ``None``。"""
    if not path.is_file():
        return None
    try:
        data: dict[str, Any] = json.loads(path.read_text(encoding="utf-8"))
        code = str(data.get("license_code", "")).strip()
        return code or None
    except (OSError, json.JSONDecodeError, TypeError):
        return None


def check_stored_license(path: Path, *, device_id: str | None = None) -> ValidationResult:
    """校验本地已保存的注册码。"""
    code = load_license_code(path)
    if code is None:
        return ValidationResult(False, "尚未激活")
    return validate_license_code(code, device_id=device_id)


__all__ = [
    "StoredLicense",
    "check_stored_license",
    "license_file_path",
    "load_license_code",
    "save_license",
]
