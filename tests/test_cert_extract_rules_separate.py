"""提取与扫描的有效期规则分文件、互不覆盖。"""

from __future__ import annotations

from pathlib import Path
from unittest.mock import patch

from fx_certscan.rules import RuleSet, Strategy, ValidityRule, save_rules

from fx.ui.dialogs import cert_profile_settings_dialog as profile_mod
from fx.ui.dialogs import cert_rule_settings_dialog as scan_mod


def test_extract_and_scan_rules_use_different_files(tmp_path: Path) -> None:
    scan_path = tmp_path / "cert_scan_rules.json"
    extract_path = tmp_path / "cert_extract_rules.json"
    scan_rules = RuleSet(
        rules=[
            ValidityRule(
                name="扫描专用质检员",
                match_substring="质量检查员",
                strategy=Strategy.OFFSET_FROM_ISSUE,
                offset_years=5,
            )
        ]
    )
    extract_rules = RuleSet(
        rules=[
            ValidityRule(
                name="提取专用质检员",
                match_substring="质量检查员",
                strategy=Strategy.OFFSET_FROM_ISSUE,
                offset_years=3,
            )
        ]
    )
    save_rules(scan_path, scan_rules)
    save_rules(extract_path, extract_rules)

    with (
        patch.object(scan_mod, "rules_file_path", return_value=scan_path),
        patch.object(profile_mod, "extract_rules_file_path", return_value=extract_path),
    ):
        loaded_scan = scan_mod.load_cert_rules()
        loaded_extract = profile_mod.load_cert_extract_rules()

    assert loaded_scan.rules[0].offset_years == 5
    assert loaded_extract.rules[0].offset_years == 3
    assert loaded_scan.rules[0].name != loaded_extract.rules[0].name
