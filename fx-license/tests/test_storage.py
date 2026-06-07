"""本地激活文件读写。"""

from __future__ import annotations

from datetime import date, timedelta
from pathlib import Path

from fx_license.codec import issue_license_code, validate_license_code
from fx_license.device import device_fingerprint
from fx_license.storage import check_stored_license, load_license_code, save_license


class TestStorage:
    def test_save_and_reload(self, tmp_path: Path) -> None:
        device = device_fingerprint()
        code = issue_license_code(device, date.today() + timedelta(days=30))
        result = validate_license_code(code, device_id=device)
        path = tmp_path / "license.json"
        save_license(path, code, result)
        assert load_license_code(path) == code
        stored = check_stored_license(path, device_id=device)
        assert stored.ok
