"""注册码签发与校验。"""

from __future__ import annotations

from datetime import date, timedelta

from fx_license.codec import issue_license_code, validate_license_code
from fx_license.device import device_fingerprint


class TestLicenseCodec:
    def test_issue_and_validate_roundtrip(self) -> None:
        device = device_fingerprint()
        expires = date.today() + timedelta(days=30)
        code = issue_license_code(device, expires)
        assert code.startswith("FX1-")
        result = validate_license_code(code, device_id=device)
        assert result.ok
        assert result.payload is not None
        assert result.payload.expires_at == expires

    def test_wrong_device_rejected(self) -> None:
        code = issue_license_code("A" * 32, date.today() + timedelta(days=1))
        result = validate_license_code(code, device_id="B" * 32)
        assert not result.ok
        assert "设备" in result.message

    def test_expired_rejected(self) -> None:
        device = device_fingerprint()
        code = issue_license_code(device, date.today() - timedelta(days=1))
        result = validate_license_code(code, device_id=device)
        assert not result.ok
        assert "到期" in result.message

    def test_tampered_signature_rejected(self) -> None:
        device = device_fingerprint()
        code = issue_license_code(device, date.today() + timedelta(days=7))
        bad = code[:-4] + "XXXX"
        result = validate_license_code(bad, device_id=device)
        assert not result.ok
